"""Shared runtime operational policy helper backed by SystemConfig."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.config import BackendSettings
from neth_backend.db.models import SystemConfig

POLICY_KEYS = (
    "heartbeat_cadence_sec",
    "low_battery_pct",
    "critical_battery_pct",
    "high_storage_pct",
    "gateway_stale_sec",
    "warm_cache_max_mb",
    "warm_cache_ttl_days",
    "archive_after_days",
)


async def get_effective_policies(
    db: AsyncSession, settings: BackendSettings
) -> dict[str, Any]:
    policies: dict[str, Any] = {
        key: getattr(settings, key) for key in POLICY_KEYS
    }
    res = await db.execute(
        select(SystemConfig).where(SystemConfig.key.in_(POLICY_KEYS))
    )
    for row in res.scalars().all():
        try:
            policies[row.key] = json.loads(row.value_json)
        except Exception:
            pass
    return policies
