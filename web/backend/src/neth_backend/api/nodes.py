"""Node and Gateway status REST endpoints (FR-MAP-01..03, FR-BUF-03)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.config import BackendSettings
from neth_backend.db.models import Detection, GatewayStatus, Node, Telemetry, User
from neth_backend.security.rbac import get_db, get_settings, require_ranger_or_admin
from neth_backend.services.policies import get_effective_policies

router = APIRouter(tags=["nodes"])


async def _enrich_node(db: AsyncSession, node: Node) -> dict[str, Any]:
    tel_res = await db.execute(
        select(Telemetry)
        .where(Telemetry.node_id == node.node_id)
        .order_by(Telemetry.ts.desc())
        .limit(1)
    )
    latest_tel = tel_res.scalar_one_or_none()

    det_res = await db.execute(
        select(Detection)
        .where(Detection.node_id == node.node_id)
        .order_by(Detection.ts.desc())
        .limit(1)
    )
    latest_det = det_res.scalar_one_or_none()

    return {
        "node_id": node.node_id,
        "type": node.type,
        "lat": node.lat,
        "lng": node.lng,
        "status": node.status,
        "battery_pct": round(node.battery_pct, 2),
        "storage_pct": round(node.storage_pct, 2),
        "last_heartbeat_at": (
            node.last_heartbeat_at.isoformat() if node.last_heartbeat_at else None
        ),
        "heartbeat_cadence_sec": node.heartbeat_cadence_sec,
        "latest_climate": (
            {
                "temp_c": latest_tel.temp_c,
                "humidity_pct": latest_tel.humidity_pct,
                "pressure_hpa": latest_tel.pressure_hpa,
                "photo_count": latest_tel.photo_count,
                "hops": latest_tel.hops,
                "rssi_dbm": latest_tel.rssi_dbm,
                "snr_db": latest_tel.snr_db,
            }
            if latest_tel
            else None
        ),
        "latest_detection": (
            {
                "id": latest_det.id,
                "label": latest_det.label,
                "confidence": latest_det.confidence,
                "ts": latest_det.ts.isoformat(),
                "hops": latest_det.hops,
            }
            if latest_det
            else None
        ),
    }


@router.get("/nodes")
async def list_nodes(
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[dict[str, Any]]:
    res = await db.execute(select(Node).order_by(Node.node_id.asc()))
    nodes = list(res.scalars().all())
    return [await _enrich_node(db, n) for n in nodes]


@router.get("/nodes/{node_id}")
async def get_node(
    node_id: str,
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    res = await db.execute(select(Node).where(Node.node_id == node_id))
    node = res.scalar_one_or_none()
    if node is None:
        raise HTTPException(status_code=404, detail="Node not found")
    return await _enrich_node(db, node)


@router.get("/gateways/status")
async def list_gateway_statuses(
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> list[dict[str, Any]]:
    policies = await get_effective_policies(db, settings)
    stale_sec = int(policies["gateway_stale_sec"])
    now = datetime.now(timezone.utc)
    res = await db.execute(select(GatewayStatus).order_by(GatewayStatus.gateway_id.asc()))
    out: list[dict[str, Any]] = []
    for gw in res.scalars().all():
        age_sec = (now - gw.last_seen_at).total_seconds()
        out.append(
            {
                "gateway_id": gw.gateway_id,
                "last_seen_at": gw.last_seen_at.isoformat(),
                "is_stale": age_sec > stale_sec,
                "buffer_depth": gw.buffer_depth,
                "broker_lag_ms": gw.broker_lag_ms,
                "rssi_dbm": gw.rssi_dbm,
                "snr_db": gw.snr_db,
                "spreading_factor": gw.spreading_factor,
                "band_mhz": gw.band_mhz,
                "rx_ok_count": gw.rx_ok_count,
                "rx_quarantine_count": gw.rx_quarantine_count,
            }
        )
    return out
