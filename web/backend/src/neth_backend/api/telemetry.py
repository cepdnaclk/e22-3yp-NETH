"""Telemetry query and gateway-authenticated uplink ingestion endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.config import BackendSettings
from neth_backend.db.models import Telemetry, User
from neth_backend.security.rbac import (
    Role,
    get_db,
    get_settings,
    get_upload_actor,
    require_ranger_or_admin,
)
from neth_backend.services.ingestion import ingest_mqtt_message

router = APIRouter(prefix="/telemetry", tags=["telemetry"])


class DirectUplinkIn(BaseModel):
    topic: str = "neth/v1/uplink/GW-01"
    payload: dict[str, Any]


@router.get("")
async def list_telemetry(
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    node_id: str | None = Query(default=None),
    start_date: datetime | None = Query(default=None),
    end_date: datetime | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
) -> list[dict[str, Any]]:
    stmt = select(Telemetry).order_by(Telemetry.ts.desc()).limit(limit)
    if node_id:
        stmt = stmt.where(Telemetry.node_id == node_id)
    if start_date:
        stmt = stmt.where(Telemetry.ts >= start_date)
    if end_date:
        stmt = stmt.where(Telemetry.ts <= end_date)
    res = await db.execute(stmt)
    return [
        {
            "id": r.id,
            "node_id": r.node_id,
            "ts": r.ts.isoformat(),
            "gateway_received_at": r.gateway_received_at.isoformat(),
            "ingested_at": r.ingested_at.isoformat(),
            "battery_pct": r.battery_pct,
            "storage_pct": r.storage_pct,
            "lat": r.lat,
            "lng": r.lng,
            "temp_c": r.temp_c,
            "humidity_pct": r.humidity_pct,
            "pressure_hpa": r.pressure_hpa,
            "photo_count": r.photo_count,
            "hops": r.hops,
            "rssi_dbm": r.rssi_dbm,
            "snr_db": r.snr_db,
        }
        for r in res.scalars().all()
    ]


@router.post("/ingest")
async def direct_ingest(
    request: Request,
    body: DirectUplinkIn,
    actor: Annotated[User | str, Depends(get_upload_actor)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> dict[str, Any]:
    if isinstance(actor, User) and actor.role != Role.SUPER_ADMIN.value:
        raise HTTPException(status_code=403, detail="Only Super Admin or Gateway token may direct-ingest")
    return await ingest_mqtt_message(
        db,
        body.topic,
        body.payload,
        settings,
        hub=request.app.state.realtime_hub,
    )
