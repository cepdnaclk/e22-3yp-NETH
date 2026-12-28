"""Super Admin configuration, storage tiering ops, health, and quarantine endpoints (FR-ADM-02..03)."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.config import BackendSettings
from neth_backend.db.models import (
    Alert,
    AuditLog,
    GatewayStatus,
    Image,
    Node,
    QuarantinedMessage,
    SystemConfig,
    User,
)
from neth_backend.security.middleware import client_ip_from_request
from neth_backend.security.rbac import get_db, get_settings, require_super_admin
from neth_backend.services.policies import POLICY_KEYS, get_effective_policies
from neth_backend.storage.tiering import TieredStorageManager

router = APIRouter(prefix="/admin", tags=["admin"])


class PolicyUpdateRequest(BaseModel):
    heartbeat_cadence_sec: int | None = Field(default=None, ge=60, le=86400)
    low_battery_pct: float | None = Field(default=None, ge=1.0, le=99.0)
    critical_battery_pct: float | None = Field(default=None, ge=1.0, le=99.0)
    high_storage_pct: float | None = Field(default=None, ge=10.0, le=99.0)
    gateway_stale_sec: int | None = Field(default=None, ge=15, le=86400)
    warm_cache_max_mb: int | None = Field(default=None, ge=1, le=65536)
    warm_cache_ttl_days: int | None = Field(default=None, ge=1, le=3650)
    archive_after_days: int | None = Field(default=None, ge=1, le=3650)


class ArchiveRequest(BaseModel):
    older_than_days: int | None = Field(default=None, ge=0, le=3650)


@router.get("/config")
async def get_admin_config(
    _admin: Annotated[User, Depends(require_super_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> dict[str, Any]:
    return await get_effective_policies(db, settings)


@router.put("/config")
async def update_admin_config(
    request: Request,
    payload: PolicyUpdateRequest,
    admin: Annotated[User, Depends(require_super_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> dict[str, Any]:
    updates = payload.model_dump(exclude_none=True)
    for key, val in updates.items():
        if key not in POLICY_KEYS:
            continue
        res = await db.execute(select(SystemConfig).where(SystemConfig.key == key))
        row = res.scalar_one_or_none()
        encoded = json.dumps(val)
        if row is None:
            db.add(SystemConfig(key=key, value_json=encoded, updated_by=admin.id))
        else:
            row.value_json = encoded
            row.updated_by = admin.id

    db.add(
        AuditLog(
            actor_user_id=admin.id,
            action="POLICY_UPDATED",
            entity_type="system_config",
            entity_id="policies",
            details_json=json.dumps(updates),
            ip_address=client_ip_from_request(request),
        )
    )
    await db.commit()
    return await get_effective_policies(db, settings)


@router.post("/storage/evict")
async def trigger_cache_eviction(
    request: Request,
    _admin: Annotated[User, Depends(require_super_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> dict[str, int]:
    policies = await get_effective_policies(db, settings)
    storage: TieredStorageManager = request.app.state.storage_manager
    return await storage.run_eviction(
        db=db,
        warm_cache_max_mb=int(policies["warm_cache_max_mb"]),
        warm_cache_ttl_days=int(policies["warm_cache_ttl_days"]),
    )


@router.post("/storage/archive")
async def trigger_cold_archive(
    request: Request,
    admin: Annotated[User, Depends(require_super_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    body: ArchiveRequest | None = None,
) -> dict[str, int]:
    policies = await get_effective_policies(db, settings)
    days = (
        body.older_than_days
        if body and body.older_than_days is not None
        else int(policies["archive_after_days"])
    )
    storage: TieredStorageManager = request.app.state.storage_manager
    return await storage.archive_cold_images(
        db=db,
        older_than_days=days,
        actor=admin,
        ip_address=client_ip_from_request(request),
    )


@router.get("/health")
async def get_admin_health(
    request: Request,
    _admin: Annotated[User, Depends(require_super_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> dict[str, Any]:
    storage: TieredStorageManager = request.app.state.storage_manager
    warm_stats = await storage.warm_cache.stats()
    orig_stats = await storage.object_store.bucket_stats(storage.originals_bucket)
    arch_stats = await storage.object_store.bucket_stats(storage.archive_bucket)

    gw_rows = list((await db.execute(select(GatewayStatus))).scalars().all())
    node_count = int((await db.execute(select(func.count()).select_from(Node))).scalar_one())
    unack_alerts = int(
        (
            await db.execute(
                select(func.count()).select_from(Alert).where(Alert.ack_at.is_(None))
            )
        ).scalar_one()
    )
    quarantine_count = int(
        (
            await db.execute(select(func.count()).select_from(QuarantinedMessage))
        ).scalar_one()
    )
    image_count = int((await db.execute(select(func.count()).select_from(Image))).scalar_one())

    return {
        "gateways": [
            {
                "gateway_id": g.gateway_id,
                "last_seen_at": g.last_seen_at.isoformat(),
                "buffer_depth": g.buffer_depth,
                "broker_lag_ms": g.broker_lag_ms,
                "rssi_dbm": g.rssi_dbm,
                "snr_db": g.snr_db,
                "spreading_factor": g.spreading_factor,
                "band_mhz": g.band_mhz,
                "rx_ok_count": g.rx_ok_count,
                "rx_quarantine_count": g.rx_quarantine_count,
            }
            for g in gw_rows
        ],
        "storage": {
            "warm_cache": warm_stats,
            "originals_bucket": {"name": storage.originals_bucket, **orig_stats},
            "archive_bucket": {"name": storage.archive_bucket, **arch_stats},
            "total_images": image_count,
        },
        "counts": {
            "nodes": node_count,
            "unacknowledged_alerts": unack_alerts,
            "quarantined_messages": quarantine_count,
        },
    }


@router.get("/quarantine")
async def list_quarantined_messages(
    _admin: Annotated[User, Depends(require_super_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, Any]]:
    res = await db.execute(
        select(QuarantinedMessage)
        .order_by(QuarantinedMessage.received_at.desc())
        .limit(limit)
    )
    return [
        {
            "id": q.id,
            "gateway_id": q.gateway_id,
            "topic": q.topic,
            "raw_payload": q.raw_payload,
            "error_reason": q.error_reason,
            "received_at": q.received_at.isoformat(),
        }
        for q in res.scalars().all()
    ]


@router.get("/audit-logs")
async def list_audit_logs(
    _admin: Annotated[User, Depends(require_super_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, Any]]:
    res = await db.execute(
        select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit)
    )
    return [
        {
            "id": a.id,
            "actor_user_id": a.actor_user_id,
            "action": a.action,
            "entity_type": a.entity_type,
            "entity_id": a.entity_id,
            "details": json.loads(a.details_json or "{}"),
            "ip_address": a.ip_address,
            "created_at": a.created_at.isoformat(),
        }
        for a in res.scalars().all()
    ]
