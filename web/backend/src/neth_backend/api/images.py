"""Gallery, bulk image ingestion, starring, and classification correction endpoints."""

from __future__ import annotations

from datetime import datetime
import json
import math
from pathlib import Path
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.config import BackendSettings
from neth_backend.db.models import (
    AuditLog,
    Classification,
    ClassificationHistory,
    Image,
    StarredCategory,
    User,
)
from neth_backend.security.middleware import client_ip_from_request
from neth_backend.security.rbac import (
    get_db,
    get_settings,
    get_upload_actor,
    require_ranger_or_admin,
)
from neth_backend.services.images import (
    MAX_BATCH_FILES,
    MAX_IMAGE_FILE_BYTES,
    correct_image_classification,
    ingest_single_image,
    parse_iso_utc,
)
from neth_backend.services.policies import get_effective_policies
from neth_backend.storage.tiering import TieredStorageManager

from .detections import escape_like

router = APIRouter(prefix="/images", tags=["images"])


class StarRequest(BaseModel):
    starred: bool


class StarCategoryRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=64)


class ClassificationUpdateRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=64)
    reason: str | None = Field(default=None, max_length=255)


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


@router.post("/bulk", status_code=status.HTTP_201_CREATED)
async def bulk_upload_images(
    request: Request,
    actor: Annotated[User | str, Depends(get_upload_actor)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    files: list[UploadFile] = File(...),
    default_node_id: str | None = Form(default=None),
    captured_at_overrides: str | None = Form(default=None),
) -> dict[str, Any]:
    ip = client_ip_from_request(request)
    request.app.state.rate_limiter.check("upload", ip, settings.rate_limit_upload_per_min)

    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(status_code=400, detail=f"Batch limit is {MAX_BATCH_FILES} files")

    overrides: dict[str, datetime] = {}
    if captured_at_overrides:
        try:
            raw_map = json.loads(captured_at_overrides)
            if not isinstance(raw_map, dict):
                raise ValueError("captured_at_overrides must be a JSON object")
            for k, v in raw_map.items():
                parsed = parse_iso_utc(str(v))
                if parsed is not None:
                    overrides[Path(str(k)).name] = parsed
        except Exception as exc:
            raise HTTPException(
                status_code=422, detail=f"Invalid captured_at_overrides: {exc}"
            ) from exc

    policies = await get_effective_policies(db, settings)
    ttl_days = int(policies["warm_cache_ttl_days"])
    storage: TieredStorageManager = request.app.state.storage_manager
    actor_uid = actor.id if isinstance(actor, User) else None

    results: list[dict[str, Any]] = []
    for upload in files:
        safe_name = Path(upload.filename or "upload.jpg").name
        chunks: list[bytes] = []
        total = 0
        oversized = False
        while True:
            chunk = await upload.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_IMAGE_FILE_BYTES:
                oversized = True
                break
            chunks.append(chunk)

        if oversized:
            results.append(
                {
                    "filename": safe_name,
                    "status": "rejected",
                    "reason": "File exceeds 15MB limit",
                }
            )
            continue

        raw_bytes = b"".join(chunks)
        res = await ingest_single_image(
            db=db,
            storage=storage,
            filename=safe_name,
            raw_bytes=raw_bytes,
            default_node_id=default_node_id,
            captured_at_override=overrides.get(safe_name),
            warm_cache_ttl_days=ttl_days,
            actor_user_id=actor_uid,
            ip_address=ip,
        )
        results.append(res)

    return {
        "total": len(results),
        "ingested": sum(1 for r in results if r["status"] == "ingested"),
        "duplicates": sum(1 for r in results if r["status"] == "duplicate"),
        "needs_confirmation": sum(
            1 for r in results if r["status"] == "needs_confirmation"
        ),
        "rejected": sum(1 for r in results if r["status"] == "rejected"),
        "results": results,
    }


@router.get("/starred-categories")
async def list_starred_categories(
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[dict[str, Any]]:
    res = await db.execute(select(StarredCategory).order_by(StarredCategory.label.asc()))
    return [
        {"label": c.label, "starred_by": c.starred_by, "created_at": c.created_at.isoformat()}
        for c in res.scalars().all()
    ]


@router.post("/starred-categories", status_code=status.HTTP_201_CREATED)
async def star_category(
    request: Request,
    payload: StarCategoryRequest,
    user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> dict[str, Any]:
    label = payload.label.strip()
    existing = await db.execute(
        select(StarredCategory).where(StarredCategory.label == label)
    )
    cat = existing.scalar_one_or_none()
    if cat is None:
        cat = StarredCategory(label=label, starred_by=user.id)
        db.add(cat)
        db.add(
            AuditLog(
                actor_user_id=user.id,
                action="CATEGORY_STARRED",
                entity_type="category",
                entity_id=label,
                ip_address=client_ip_from_request(request),
            )
        )
        await db.commit()

        # Pin any warm-cached images with this species label
        policies = await get_effective_policies(db, settings)
        storage: TieredStorageManager = request.app.state.storage_manager
        img_res = await db.execute(
            select(Image)
            .join(Classification, Classification.image_id == Image.id)
            .where(Classification.label == label, Image.tier == "warm")
        )
        for img in img_res.scalars().all():
            await storage.sync_pin_state(db, img, int(policies["warm_cache_ttl_days"]))

    return {"label": cat.label, "starred": True}


@router.delete("/starred-categories/{label}")
async def unstar_category(
    request: Request,
    label: str,
    user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> dict[str, Any]:
    res = await db.execute(
        select(StarredCategory).where(StarredCategory.label == label)
    )
    cat = res.scalar_one_or_none()
    if cat is None:
        raise HTTPException(status_code=404, detail="Starred category not found")
    await db.delete(cat)
    db.add(
        AuditLog(
            actor_user_id=user.id,
            action="CATEGORY_UNSTARRED",
            entity_type="category",
            entity_id=label,
            ip_address=client_ip_from_request(request),
        )
    )
    await db.commit()

    policies = await get_effective_policies(db, settings)
    storage: TieredStorageManager = request.app.state.storage_manager
    img_res = await db.execute(
        select(Image)
        .join(Classification, Classification.image_id == Image.id)
        .where(Classification.label == label, Image.tier == "warm")
    )
    for img in img_res.scalars().all():
        await storage.sync_pin_state(db, img, int(policies["warm_cache_ttl_days"]))
    return {"label": label, "starred": False}


@router.get("")
async def list_gallery_images(
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    node_id: str | None = Query(default=None),
    species: str | None = Query(default=None),
    lat: float | None = Query(default=None, ge=-90.0, le=90.0),
    lng: float | None = Query(default=None, ge=-180.0, le=180.0),
    radius_km: float | None = Query(default=None, gt=0.0, le=1000.0),
    start_date: datetime | None = Query(default=None),
    end_date: datetime | None = Query(default=None),
    starred: bool | None = Query(default=None),
    tier: str | None = Query(default=None),
    limit: int = Query(default=24, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    stmt = (
        select(Image, Classification)
        .outerjoin(Classification, Classification.image_id == Image.id)
        .order_by(Image.captured_at.desc())
    )
    if node_id:
        stmt = stmt.where(Image.node_id == node_id)
    if species:
        pattern = f"%{escape_like(species.strip())}%"
        stmt = stmt.where(Classification.label.ilike(pattern, escape="\\"))
    if start_date:
        stmt = stmt.where(Image.captured_at >= start_date)
    if end_date:
        stmt = stmt.where(Image.captured_at <= end_date)
    if starred is not None:
        stmt = stmt.where(Image.starred.is_(starred))
    if tier:
        stmt = stmt.where(Image.tier == tier)
    if lat is not None and lng is not None and radius_km is not None:
        dlat = radius_km / 111.0
        dlng = radius_km / max(10.0, 111.0 * math.cos(math.radians(lat)))
        stmt = stmt.where(
            Image.lat.is_not(None),
            Image.lng.is_not(None),
            Image.lat >= lat - dlat,
            Image.lat <= lat + dlat,
            Image.lng >= lng - dlng,
            Image.lng <= lng + dlng,
        )

    rows = (await db.execute(stmt)).all()
    if lat is not None and lng is not None and radius_km is not None:
        rows = [
            (img, cls)
            for img, cls in rows
            if img.lat is not None
            and img.lng is not None
            and _haversine_km(lat, lng, img.lat, img.lng) <= radius_km
        ]

    total = len(rows)
    paged = rows[offset : offset + limit]
    items = [
        {
            "id": img.id,
            "node_id": img.node_id,
            "captured_at": img.captured_at.isoformat(),
            "ingested_at": img.ingested_at.isoformat(),
            "checksum_sha256": img.checksum_sha256,
            "mime_type": img.mime_type,
            "size_bytes": img.size_bytes,
            "width": img.width,
            "height": img.height,
            "tier": img.tier,
            "starred": img.starred,
            "thumbnail_url": f"/api/v1/images/{img.id}/thumbnail",
            "original_url": f"/api/v1/images/{img.id}/original",
            "context": {
                "battery_pct": img.battery_pct,
                "temp_c": img.temp_c,
                "humidity_pct": img.humidity_pct,
                "pressure_hpa": img.pressure_hpa,
                "lat": img.lat,
                "lng": img.lng,
            },
            "classification": (
                {
                    "label": cls.label,
                    "confidence": cls.confidence,
                    "source": cls.source,
                    "edge_label": cls.edge_label,
                    "edge_confidence": cls.edge_confidence,
                    "corrected_by": cls.corrected_by,
                    "corrected_at": (
                        cls.corrected_at.isoformat() if cls.corrected_at else None
                    ),
                }
                if cls
                else None
            ),
        }
        for img, cls in paged
    ]
    return {"total": total, "limit": limit, "offset": offset, "items": items}


@router.get("/{image_id}/thumbnail")
async def get_thumbnail(
    request: Request,
    image_id: str,
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> Response:
    res = await db.execute(select(Image).where(Image.id == image_id))
    img = res.scalar_one_or_none()
    if img is None:
        raise HTTPException(status_code=404, detail="Image not found")
    policies = await get_effective_policies(db, settings)
    storage: TieredStorageManager = request.app.state.storage_manager
    data = await storage.read_thumbnail(db, img, int(policies["warm_cache_ttl_days"]))
    if data is None:
        raise HTTPException(status_code=404, detail="Thumbnail bytes not found")
    return Response(
        content=data,
        media_type="image/webp",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/{image_id}/original")
async def get_original(
    request: Request,
    image_id: str,
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> Response:
    res = await db.execute(select(Image).where(Image.id == image_id))
    img = res.scalar_one_or_none()
    if img is None:
        raise HTTPException(status_code=404, detail="Image not found")
    policies = await get_effective_policies(db, settings)
    storage: TieredStorageManager = request.app.state.storage_manager
    data = await storage.read_original(db, img, int(policies["warm_cache_ttl_days"]))
    if data is None:
        raise HTTPException(status_code=404, detail="Original image bytes not found")
    return Response(
        content=data,
        media_type=img.mime_type,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.post("/{image_id}/star")
async def toggle_star_image(
    request: Request,
    image_id: str,
    payload: StarRequest,
    user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> dict[str, Any]:
    res = await db.execute(select(Image).where(Image.id == image_id))
    img = res.scalar_one_or_none()
    if img is None:
        raise HTTPException(status_code=404, detail="Image not found")
    img.starred = payload.starred
    db.add(
        AuditLog(
            actor_user_id=user.id,
            action="IMAGE_STARRED" if payload.starred else "IMAGE_UNSTARRED",
            entity_type="image",
            entity_id=img.id,
            ip_address=client_ip_from_request(request),
        )
    )
    await db.commit()
    policies = await get_effective_policies(db, settings)
    storage: TieredStorageManager = request.app.state.storage_manager
    await storage.sync_pin_state(db, img, int(policies["warm_cache_ttl_days"]))
    return {"id": img.id, "starred": img.starred}


@router.patch("/{image_id}/classification")
async def update_classification(
    request: Request,
    image_id: str,
    payload: ClassificationUpdateRequest,
    user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    res = await db.execute(select(Image).where(Image.id == image_id))
    img = res.scalar_one_or_none()
    if img is None:
        raise HTTPException(status_code=404, detail="Image not found")
    try:
        cls = await correct_image_classification(
            db,
            image_row=img,
            new_label=payload.label,
            actor=user,
            reason=payload.reason,
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    hist_res = await db.execute(
        select(ClassificationHistory)
        .where(ClassificationHistory.image_id == image_id)
        .order_by(ClassificationHistory.changed_at.desc())
    )
    history = [
        {
            "previous_label": h.previous_label,
            "new_label": h.new_label,
            "changed_by": h.changed_by,
            "reason": h.reason,
            "changed_at": h.changed_at.isoformat(),
        }
        for h in hist_res.scalars().all()
    ]
    return {
        "image_id": image_id,
        "label": cls.label,
        "source": cls.source,
        "edge_label": cls.edge_label,
        "edge_confidence": cls.edge_confidence,
        "corrected_by": cls.corrected_by,
        "corrected_at": cls.corrected_at.isoformat() if cls.corrected_at else None,
        "history": history,
    }
