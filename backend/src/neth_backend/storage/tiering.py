"""Tiered storage lifecycle manager: warm cache, object bucket, eviction, and cold archive."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.config import BackendSettings
from neth_backend.db.models import AuditLog, Classification, Image, StarredCategory, User

from .object_store import ObjectStore
from .warm_cache import WarmCache

MAX_WARM_ORIGINAL_BYTES = 2 * 1024 * 1024


class TieredStorageManager:
    """Coordinates warm cache (Redis) + originals bucket + cold archive bucket."""

    def __init__(
        self,
        settings: BackendSettings,
        object_store: ObjectStore,
        warm_cache: WarmCache,
    ) -> None:
        self._settings = settings
        self.object_store = object_store
        self.warm_cache = warm_cache

    @property
    def originals_bucket(self) -> str:
        return self._settings.s3_originals_bucket

    @property
    def archive_bucket(self) -> str:
        return self._settings.s3_archive_bucket

    async def ensure_ready(self) -> None:
        await self.object_store.ensure_buckets(
            (self.originals_bucket, self.archive_bucket)
        )

    @staticmethod
    def _thumb_cache_key(image_id: str) -> str:
        return f"thumb:{image_id}"

    @staticmethod
    def _orig_cache_key(image_id: str) -> str:
        return f"orig:{image_id}"

    async def _is_category_starred(self, db: AsyncSession, label: str | None) -> bool:
        if not label:
            return False
        res = await db.execute(
            select(StarredCategory).where(StarredCategory.label == label)
        )
        return res.scalar_one_or_none() is not None

    async def store_ingested_image(
        self,
        db: AsyncSession,
        image_row: Image,
        original_bytes: bytes,
        thumb_bytes: bytes,
        effective_label: str | None,
        warm_cache_ttl_days: int,
    ) -> None:
        await self.object_store.put_object(
            self.originals_bucket,
            image_row.object_key,
            original_bytes,
            content_type=image_row.mime_type,
        )
        await self.object_store.put_object(
            self.originals_bucket,
            image_row.thumb_key,
            thumb_bytes,
            content_type="image/webp",
        )

        is_pinned = image_row.starred or await self._is_category_starred(db, effective_label)
        ttl = None if is_pinned else warm_cache_ttl_days
        await self.warm_cache.put_bytes(self._thumb_cache_key(image_row.id), thumb_bytes, ttl)
        if len(original_bytes) <= MAX_WARM_ORIGINAL_BYTES:
            await self.warm_cache.put_bytes(
                self._orig_cache_key(image_row.id), original_bytes, ttl
            )
        image_row.tier = "warm"

    async def read_thumbnail(
        self, db: AsyncSession, image_row: Image, warm_cache_ttl_days: int
    ) -> bytes | None:
        cache_key = self._thumb_cache_key(image_row.id)
        cached = await self.warm_cache.get_bytes(cache_key)
        if cached is not None:
            image_row.last_accessed_at = datetime.now(timezone.utc)
            await db.commit()
            return cached

        bucket = (
            self.archive_bucket if image_row.tier == "archive" else self.originals_bucket
        )
        data = await self.object_store.get_object(bucket, image_row.thumb_key)
        if data is None:
            return None

        cls_res = await db.execute(
            select(Classification).where(Classification.image_id == image_row.id)
        )
        cls = cls_res.scalar_one_or_none()
        is_pinned = image_row.starred or await self._is_category_starred(
            db, cls.label if cls else None
        )
        ttl = None if is_pinned else warm_cache_ttl_days
        await self.warm_cache.put_bytes(cache_key, data, ttl)
        image_row.last_accessed_at = datetime.now(timezone.utc)
        await db.commit()
        return data

    async def read_original(
        self, db: AsyncSession, image_row: Image, warm_cache_ttl_days: int
    ) -> bytes | None:
        cache_key = self._orig_cache_key(image_row.id)
        cached = await self.warm_cache.get_bytes(cache_key)
        if cached is not None:
            image_row.last_accessed_at = datetime.now(timezone.utc)
            await db.commit()
            return cached

        bucket = (
            self.archive_bucket if image_row.tier == "archive" else self.originals_bucket
        )
        data = await self.object_store.get_object(bucket, image_row.object_key)
        if data is None:
            return None

        cls_res = await db.execute(
            select(Classification).where(Classification.image_id == image_row.id)
        )
        cls = cls_res.scalar_one_or_none()
        is_pinned = image_row.starred or await self._is_category_starred(
            db, cls.label if cls else None
        )
        if is_pinned and len(data) <= MAX_WARM_ORIGINAL_BYTES:
            await self.warm_cache.put_bytes(cache_key, data, None)
        image_row.last_accessed_at = datetime.now(timezone.utc)
        await db.commit()
        return data

    async def sync_pin_state(
        self, db: AsyncSession, image_row: Image, warm_cache_ttl_days: int
    ) -> None:
        cls_res = await db.execute(
            select(Classification).where(Classification.image_id == image_row.id)
        )
        cls = cls_res.scalar_one_or_none()
        is_pinned = image_row.starred or await self._is_category_starred(
            db, cls.label if cls else None
        )
        for key in (
            self._thumb_cache_key(image_row.id),
            self._orig_cache_key(image_row.id),
        ):
            if is_pinned:
                await self.warm_cache.pin_key(key)
            else:
                await self.warm_cache.set_ttl(key, warm_cache_ttl_days)

    async def run_eviction(
        self,
        db: AsyncSession,
        warm_cache_max_mb: int,
        warm_cache_ttl_days: int,
        now_override: datetime | None = None,
    ) -> dict[str, int]:
        """Evict unstarred warm-cache entries by age or capacity (FR-STO-04..05)."""
        now = now_override or datetime.now(timezone.utc)
        age_cutoff = now - timedelta(days=warm_cache_ttl_days)
        max_bytes = warm_cache_max_mb * 1024 * 1024

        starred_cats = set(
            (await db.execute(select(StarredCategory.label))).scalars().all()
        )
        res = await db.execute(
            select(Image, Classification.label)
            .outerjoin(Classification, Classification.image_id == Image.id)
            .where(Image.tier == "warm")
            .order_by(Image.last_accessed_at.asc())
        )
        candidates = res.all()

        evicted_age = 0
        evicted_capacity = 0
        remaining_unstarred: list[Image] = []

        for img, label in candidates:
            if img.starred or (label and label in starred_cats):
                continue
            if img.last_accessed_at <= age_cutoff:
                await self.warm_cache.delete_key(self._thumb_cache_key(img.id))
                await self.warm_cache.delete_key(self._orig_cache_key(img.id))
                img.tier = "bucket"
                evicted_age += 1
            else:
                remaining_unstarred.append(img)

        stats = await self.warm_cache.stats()
        cur_bytes = stats["total_bytes"]
        for img in remaining_unstarred:
            if cur_bytes <= max_bytes:
                break
            t_deleted = await self.warm_cache.delete_key(self._thumb_cache_key(img.id))
            o_deleted = await self.warm_cache.delete_key(self._orig_cache_key(img.id))
            if t_deleted or o_deleted:
                img.tier = "bucket"
                evicted_capacity += 1
                cur_bytes = (await self.warm_cache.stats())["total_bytes"]

        await db.commit()
        return {
            "evicted_age": evicted_age,
            "evicted_capacity": evicted_capacity,
            "warm_cache_bytes": (await self.warm_cache.stats())["total_bytes"],
        }

    async def archive_cold_images(
        self,
        db: AsyncSession,
        older_than_days: int,
        actor: User,
        ip_address: str | None = None,
        now_override: datetime | None = None,
    ) -> dict[str, int]:
        """Move unstarred bucket-tier cold originals into archive bucket (FR-STO-06)."""
        now = now_override or datetime.now(timezone.utc)
        cutoff = now - timedelta(days=older_than_days)
        starred_cats = set(
            (await db.execute(select(StarredCategory.label))).scalars().all()
        )
        res = await db.execute(
            select(Image, Classification.label)
            .outerjoin(Classification, Classification.image_id == Image.id)
            .where(
                Image.tier == "bucket",
                Image.starred.is_(False),
                Image.captured_at <= cutoff,
            )
        )

        archived_count = 0
        for img, label in res.all():
            if label and label in starred_cats:
                continue
            await self.object_store.copy_object(
                self.originals_bucket, img.object_key, self.archive_bucket, img.object_key
            )
            await self.object_store.copy_object(
                self.originals_bucket, img.thumb_key, self.archive_bucket, img.thumb_key
            )
            await self.object_store.delete_object(self.originals_bucket, img.object_key)
            await self.object_store.delete_object(self.originals_bucket, img.thumb_key)
            img.tier = "archive"
            archived_count += 1

        db.add(
            AuditLog(
                actor_user_id=actor.id,
                action="IMAGES_ARCHIVED",
                entity_type="storage",
                entity_id=self.archive_bucket,
                details_json=json.dumps(
                    {"older_than_days": older_than_days, "archived_count": archived_count}
                ),
                ip_address=ip_address,
            )
        )
        await db.commit()
        return {"archived_count": archived_count}
