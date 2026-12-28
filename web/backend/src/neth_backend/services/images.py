"""Hardened bulk image processing, EXIF parsing, deduplication, and context join (FR-IMG-01..07)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import re
from typing import Any

from PIL import Image as PILImage, ImageOps
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.db.models import (
    AuditLog,
    Classification,
    ClassificationHistory,
    Detection,
    Image,
    Node,
    Telemetry,
    User,
    new_uuid,
)
from neth_backend.storage.tiering import TieredStorageManager

MAX_IMAGE_FILE_BYTES = 15 * 1024 * 1024
MAX_BATCH_FILES = 100
PILImage.MAX_IMAGE_PIXELS = 25_000_000

_ALLOWED_FORMATS = {"JPEG": ("image/jpeg", "jpg"), "PNG": ("image/png", "png"), "WEBP": ("image/webp", "webp")}
_NODE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
_FILENAME_TS_RE = re.compile(
    r"(?:^|[_-])(?P<nid>[A-Za-z0-9-]{2,16})[_-](?P<date>\d{8})[_T-]?(?P<time>\d{6})"
)
_EXIF_NID_RE = re.compile(r"^(?:NID[:=])?([A-Za-z0-9_-]{1,16})$")


@dataclass(frozen=True, slots=True)
class ProcessedImagePayload:
    mime_type: str
    ext: str
    width: int
    height: int
    thumb_bytes: bytes
    exif_captured_at: datetime | None
    exif_node_id: str | None


def _parse_exif_dt(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip().replace("\x00", "")
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _extract_safe_node_id(raw: Any) -> str | None:
    if not isinstance(raw, (str, bytes)):
        return None
    text = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else raw
    text = "".join(ch for ch in text if 32 <= ord(ch) < 127).strip()
    if not text:
        return None
    m = _EXIF_NID_RE.fullmatch(text)
    if m and _NODE_ID_RE.match(m.group(1)):
        return m.group(1)
    return None


def _process_image_sync(raw_bytes: bytes) -> ProcessedImagePayload:
    # Pass 1: structure verification & format check
    with PILImage.open(io.BytesIO(raw_bytes)) as img_probe:
        fmt = (img_probe.format or "").upper()
        if fmt not in _ALLOWED_FORMATS:
            raise ValueError(f"Unsupported image format: {fmt or 'unknown'}")
        img_probe.verify()

    # Pass 2: full pixel decode + EXIF extraction + EXIF-stripped WebP thumbnail
    with PILImage.open(io.BytesIO(raw_bytes)) as img:
        img.load()
        width, height = img.size

        exif = img.getexif()
        exif_dt: datetime | None = None
        exif_nid: str | None = None
        if exif:
            exif_ifd = exif.get_ifd(0x8769) if hasattr(exif, "get_ifd") else {}
            exif_dt = (
                _parse_exif_dt(exif_ifd.get(36867))
                or _parse_exif_dt(exif.get(36867))
                or _parse_exif_dt(exif.get(306))
            )
            exif_nid = (
                _extract_safe_node_id(exif.get(270))
                or _extract_safe_node_id(exif_ifd.get(37510))
            )

        oriented = ImageOps.exif_transpose(img)
        if oriented.mode not in ("RGB", "RGBA"):
            oriented = oriented.convert("RGB")
        oriented.thumbnail((320, 240))
        thumb_buf = io.BytesIO()
        oriented.save(thumb_buf, format="WEBP", quality=80)

    mime_type, ext = _ALLOWED_FORMATS[fmt]
    return ProcessedImagePayload(
        mime_type=mime_type,
        ext=ext,
        width=width,
        height=height,
        thumb_bytes=thumb_buf.getvalue(),
        exif_captured_at=exif_dt,
        exif_node_id=exif_nid,
    )


def parse_filename_metadata(filename: str) -> tuple[str | None, datetime | None]:
    stem = Path(filename).stem
    m = _FILENAME_TS_RE.search(stem)
    if not m:
        return None, None
    nid = m.group("nid")
    if not _NODE_ID_RE.match(nid):
        nid = None
    try:
        dt = datetime.strptime(
            f"{m.group('date')}{m.group('time')}", "%Y%m%d%H%M%S"
        ).replace(tzinfo=timezone.utc)
    except ValueError:
        dt = None
    return nid, dt


def parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def _find_nearest_telemetry(
    db: AsyncSession, node_id: str, captured_at: datetime
) -> Telemetry | None:
    before_res = await db.execute(
        select(Telemetry)
        .where(Telemetry.node_id == node_id, Telemetry.ts <= captured_at)
        .order_by(Telemetry.ts.desc())
        .limit(1)
    )
    after_res = await db.execute(
        select(Telemetry)
        .where(Telemetry.node_id == node_id, Telemetry.ts > captured_at)
        .order_by(Telemetry.ts.asc())
        .limit(1)
    )
    candidates = [c for c in (before_res.scalar_one_or_none(), after_res.scalar_one_or_none()) if c]
    if not candidates:
        return None
    best = min(candidates, key=lambda r: abs((r.ts - captured_at).total_seconds()))
    if abs((best.ts - captured_at).total_seconds()) > 86400:
        return None
    return best


async def _find_nearest_detection(
    db: AsyncSession, node_id: str, captured_at: datetime
) -> Detection | None:
    before_res = await db.execute(
        select(Detection)
        .where(Detection.node_id == node_id, Detection.ts <= captured_at)
        .order_by(Detection.ts.desc())
        .limit(1)
    )
    after_res = await db.execute(
        select(Detection)
        .where(Detection.node_id == node_id, Detection.ts > captured_at)
        .order_by(Detection.ts.asc())
        .limit(1)
    )
    candidates = [c for c in (before_res.scalar_one_or_none(), after_res.scalar_one_or_none()) if c]
    if not candidates:
        return None
    best = min(candidates, key=lambda r: abs((r.ts - captured_at).total_seconds()))
    if abs((best.ts - captured_at).total_seconds()) > 900:
        return None
    return best


async def ingest_single_image(
    db: AsyncSession,
    storage: TieredStorageManager,
    filename: str,
    raw_bytes: bytes,
    default_node_id: str | None,
    captured_at_override: datetime | None,
    warm_cache_ttl_days: int,
    actor_user_id: str | None,
    ip_address: str | None = None,
) -> dict[str, Any]:
    safe_name = Path(filename).name or "upload.jpg"
    if not raw_bytes or len(raw_bytes) > MAX_IMAGE_FILE_BYTES:
        return {
            "filename": safe_name,
            "status": "rejected",
            "reason": "File empty or exceeds 15MB limit",
        }

    checksum = hashlib.sha256(raw_bytes).hexdigest()
    dup_res = await db.execute(
        select(Image).where(Image.checksum_sha256 == checksum)
    )
    existing = dup_res.scalar_one_or_none()
    if existing is not None:
        return {
            "filename": safe_name,
            "status": "duplicate",
            "image_id": existing.id,
            "checksum_sha256": checksum,
        }

    try:
        processed = await asyncio.to_thread(_process_image_sync, raw_bytes)
    except Exception as exc:
        return {
            "filename": safe_name,
            "status": "rejected",
            "reason": f"Corrupt or unsafe image: {exc}",
        }

    fn_nid, fn_dt = parse_filename_metadata(safe_name)
    resolved_nid = (
        processed.exif_node_id
        or fn_nid
        or (default_node_id.strip() if default_node_id else None)
    )
    resolved_dt = (
        processed.exif_captured_at
        or fn_dt
        or captured_at_override
    )

    missing: list[str] = []
    if not resolved_nid or not _NODE_ID_RE.match(resolved_nid):
        missing.append("node_id")
    if resolved_dt is None:
        missing.append("captured_at")
    if missing:
        return {
            "filename": safe_name,
            "status": "needs_confirmation",
            "missing": missing,
            "checksum_sha256": checksum,
        }

    assert resolved_nid is not None and resolved_dt is not None

    node_res = await db.execute(select(Node).where(Node.node_id == resolved_nid))
    if node_res.scalar_one_or_none() is None:
        db.add(Node(node_id=resolved_nid, type="camera", status="offline"))
        await db.flush()

    tel = await _find_nearest_telemetry(db, resolved_nid, resolved_dt)
    det = await _find_nearest_detection(db, resolved_nid, resolved_dt)

    img_id = new_uuid()
    object_key = f"orig/{resolved_nid}/{img_id}.{processed.ext}"
    thumb_key = f"thumb/{resolved_nid}/{img_id}.webp"

    img_row = Image(
        id=img_id,
        node_id=resolved_nid,
        captured_at=resolved_dt,
        checksum_sha256=checksum,
        object_key=object_key,
        thumb_key=thumb_key,
        mime_type=processed.mime_type,
        size_bytes=len(raw_bytes),
        width=processed.width,
        height=processed.height,
        tier="warm",
        starred=False,
        battery_pct=tel.battery_pct if tel else None,
        temp_c=tel.temp_c if tel else None,
        humidity_pct=tel.humidity_pct if tel else None,
        pressure_hpa=tel.pressure_hpa if tel else None,
        lat=tel.lat if tel else None,
        lng=tel.lng if tel else None,
        matched_detection_id=det.id if det else None,
    )
    db.add(img_row)
    await db.flush()

    eff_label = det.label if det else "unclassified"
    eff_conf = det.confidence if det else 0.0
    cls = Classification(
        image_id=img_id,
        edge_label=det.label if det else None,
        edge_confidence=det.confidence if det else None,
        label=eff_label,
        confidence=eff_conf,
        source="edge",
    )
    db.add(cls)

    await storage.store_ingested_image(
        db=db,
        image_row=img_row,
        original_bytes=raw_bytes,
        thumb_bytes=processed.thumb_bytes,
        effective_label=eff_label,
        warm_cache_ttl_days=warm_cache_ttl_days,
    )

    db.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action="IMAGE_INGESTED",
            entity_type="image",
            entity_id=img_id,
            details_json=json.dumps(
                {
                    "node_id": resolved_nid,
                    "checksum": checksum,
                    "edge_label": det.label if det else None,
                }
            ),
            ip_address=ip_address,
        )
    )
    await db.commit()

    return {
        "filename": safe_name,
        "status": "ingested",
        "image_id": img_id,
        "node_id": resolved_nid,
        "captured_at": resolved_dt.isoformat(),
        "checksum_sha256": checksum,
        "label": eff_label,
        "confidence": eff_conf,
    }


async def correct_image_classification(
    db: AsyncSession,
    image_row: Image,
    new_label: str,
    actor: User,
    reason: str | None = None,
    ip_address: str | None = None,
) -> Classification:
    clean_label = "".join(ch for ch in new_label.strip() if 32 <= ord(ch) < 127)
    if not clean_label or len(clean_label) > 64:
        raise ValueError("Label must be 1..64 printable characters")

    cls_res = await db.execute(
        select(Classification).where(Classification.image_id == image_row.id)
    )
    cls = cls_res.scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if cls is None:
        prev_label = "unclassified"
        cls = Classification(
            image_id=image_row.id,
            edge_label=None,
            edge_confidence=None,
            label=clean_label,
            confidence=1.0,
            source="human",
            corrected_by=actor.id,
            corrected_at=now,
        )
        db.add(cls)
    else:
        prev_label = cls.label
        cls.label = clean_label
        cls.source = "human"
        cls.corrected_by = actor.id
        cls.corrected_at = now

    db.add(
        ClassificationHistory(
            image_id=image_row.id,
            previous_label=prev_label,
            new_label=clean_label,
            changed_by=actor.id,
            reason=reason[:255] if reason else None,
            changed_at=now,
        )
    )
    db.add(
        AuditLog(
            actor_user_id=actor.id,
            action="CLASSIFICATION_CORRECTED",
            entity_type="image",
            entity_id=image_row.id,
            details_json=json.dumps(
                {
                    "previous_label": prev_label,
                    "new_label": clean_label,
                    "edge_label": cls.edge_label,
                    "reason": reason or "",
                }
            ),
            ip_address=ip_address,
        )
    )
    await db.commit()
    await db.refresh(cls)
    return cls
