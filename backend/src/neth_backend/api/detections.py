"""Detection event feed endpoints (FR-DET-01, FR-ING-05)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.db.models import Detection, User
from neth_backend.security.rbac import get_db, require_ranger_or_admin

router = APIRouter(prefix="/detections", tags=["detections"])


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("")
async def list_detections(
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    node_id: str | None = Query(default=None),
    species: str | None = Query(default=None),
    start_date: datetime | None = Query(default=None),
    end_date: datetime | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict[str, Any]]:
    stmt = select(Detection).order_by(Detection.ts.desc()).offset(offset).limit(limit)
    if node_id:
        stmt = stmt.where(Detection.node_id == node_id)
    if species:
        pattern = f"%{escape_like(species.strip())}%"
        stmt = stmt.where(Detection.label.ilike(pattern, escape="\\"))
    if start_date:
        stmt = stmt.where(Detection.ts >= start_date)
    if end_date:
        stmt = stmt.where(Detection.ts <= end_date)
    res = await db.execute(stmt)
    return [
        {
            "id": d.id,
            "node_id": d.node_id,
            "ts": d.ts.isoformat(),
            "gateway_received_at": d.gateway_received_at.isoformat(),
            "ingested_at": d.ingested_at.isoformat(),
            "label": d.label,
            "confidence": d.confidence,
            "hops": d.hops,
            "rssi_dbm": d.rssi_dbm,
            "snr_db": d.snr_db,
        }
        for d in res.scalars().all()
    ]
