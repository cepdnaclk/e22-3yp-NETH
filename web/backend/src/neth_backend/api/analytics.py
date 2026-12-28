"""Analytics and trend aggregation endpoints for Chart.js (FR-ANL-01..04)."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.db.models import Detection, Telemetry, User
from neth_backend.security.rbac import get_db, require_ranger_or_admin

router = APIRouter(prefix="/analytics", tags=["analytics"])


def _normalize_node_ids(node_ids: list[str] | None) -> list[str]:
    if not node_ids:
        return []
    out: list[str] = []
    for item in node_ids:
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned:
                out.append(cleaned)
    return list(dict.fromkeys(out))


@router.get("/trends")
async def get_trends(
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    node_ids: list[str] | None = Query(default=None),
    start_date: datetime | None = Query(default=None),
    end_date: datetime | None = Query(default=None),
) -> dict[str, Any]:
    selected_nodes = _normalize_node_ids(node_ids)

    tel_stmt = select(Telemetry).order_by(Telemetry.ts.asc())
    det_stmt = select(
        Detection.label,
        func.count(Detection.id).label("cnt"),
        func.avg(Detection.confidence).label("avg_conf"),
    ).group_by(Detection.label)
    det_ts_stmt = select(Detection.ts, Detection.node_id).order_by(Detection.ts.asc())

    if selected_nodes:
        tel_stmt = tel_stmt.where(Telemetry.node_id.in_(selected_nodes))
        det_stmt = det_stmt.where(Detection.node_id.in_(selected_nodes))
        det_ts_stmt = det_ts_stmt.where(Detection.node_id.in_(selected_nodes))
    if start_date:
        tel_stmt = tel_stmt.where(Telemetry.ts >= start_date)
        det_stmt = det_stmt.where(Detection.ts >= start_date)
        det_ts_stmt = det_ts_stmt.where(Detection.ts >= start_date)
    if end_date:
        tel_stmt = tel_stmt.where(Telemetry.ts <= end_date)
        det_stmt = det_stmt.where(Detection.ts <= end_date)
        det_ts_stmt = det_ts_stmt.where(Detection.ts <= end_date)

    tel_rows = list((await db.execute(tel_stmt.limit(5000))).scalars().all())
    per_node: dict[str, list[dict[str, Any]]] = defaultdict(list)
    hourly_captures: dict[str, dict[str, int]] = defaultdict(
        lambda: {"photo_count": 0, "detection_count": 0}
    )

    for row in tel_rows:
        per_node[row.node_id].append(
            {
                "ts": row.ts.isoformat(),
                "battery_pct": row.battery_pct,
                "storage_pct": row.storage_pct,
                "temp_c": row.temp_c,
                "humidity_pct": row.humidity_pct,
                "pressure_hpa": row.pressure_hpa,
                "photo_count": row.photo_count,
            }
        )
        bucket = row.ts.replace(minute=0, second=0, microsecond=0).isoformat()
        hourly_captures[bucket]["photo_count"] += max(0, row.photo_count)

    for det_ts, _nid in (await db.execute(det_ts_stmt.limit(5000))).all():
        bucket = det_ts.replace(minute=0, second=0, microsecond=0).isoformat()
        hourly_captures[bucket]["detection_count"] += 1

    species_rows = (await db.execute(det_stmt)).all()
    species_freq = [
        {
            "label": row.label,
            "count": int(row.cnt),
            "avg_confidence": round(float(row.avg_conf or 0.0), 4),
        }
        for row in species_rows
    ]
    species_freq.sort(key=lambda x: (-x["count"], x["label"]))

    capture_series = [
        {"bucket": k, **v} for k, v in sorted(hourly_captures.items(), key=lambda x: x[0])
    ]

    return {
        "nodes": [
            {"node_id": nid, "points": pts} for nid, pts in sorted(per_node.items())
        ],
        "capture_frequency": capture_series,
        "species_frequency": species_freq,
    }
