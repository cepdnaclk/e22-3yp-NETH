"""Storage-aware SD retrieval planner and score reset service (FR-RET-01..05)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.db.models import AuditLog, Node, RetrievalLog, Telemetry, User


@dataclass(frozen=True, slots=True)
class RetrievalPlanItem:
    node_id: str
    priority_score: float
    storage_pct: float
    effective_storage_pct: float
    capture_rate_per_hour: float
    storage_growth_pct_per_hour: float
    estimated_hours_until_full: float | None
    battery_pct: float
    lat: float
    lng: float
    status: str
    last_heartbeat_at: datetime | None
    retrieval_reset_at: datetime | None

    def to_dict(self) -> dict[str, object]:
        return {
            "node_id": self.node_id,
            "priority_score": self.priority_score,
            "storage_pct": self.storage_pct,
            "effective_storage_pct": self.effective_storage_pct,
            "capture_rate_per_hour": self.capture_rate_per_hour,
            "storage_growth_pct_per_hour": self.storage_growth_pct_per_hour,
            "estimated_hours_until_full": self.estimated_hours_until_full,
            "battery_pct": self.battery_pct,
            "lat": self.lat,
            "lng": self.lng,
            "status": self.status,
            "last_heartbeat_at": (
                self.last_heartbeat_at.isoformat() if self.last_heartbeat_at else None
            ),
            "retrieval_reset_at": (
                self.retrieval_reset_at.isoformat() if self.retrieval_reset_at else None
            ),
        }


def compute_node_plan(
    node: Node, recent_rows: list[Telemetry]
) -> RetrievalPlanItem:
    """Compute retrieval priority score and estimated time until SD full."""
    reset_pending = (
        node.retrieval_reset_at is not None
        and (
            node.last_heartbeat_at is None
            or node.last_heartbeat_at <= node.retrieval_reset_at
        )
    )
    if reset_pending:
        return RetrievalPlanItem(
            node_id=node.node_id,
            priority_score=0.0,
            storage_pct=round(node.storage_pct, 2),
            effective_storage_pct=0.0,
            capture_rate_per_hour=0.0,
            storage_growth_pct_per_hour=0.0,
            estimated_hours_until_full=None,
            battery_pct=round(node.battery_pct, 2),
            lat=node.lat,
            lng=node.lng,
            status=node.status,
            last_heartbeat_at=node.last_heartbeat_at,
            retrieval_reset_at=node.retrieval_reset_at,
        )

    eff_storage = max(0.0, min(100.0, float(node.storage_pct)))
    rows = recent_rows
    if node.retrieval_reset_at is not None:
        filtered = [r for r in recent_rows if r.ts > node.retrieval_reset_at]
        if filtered:
            rows = filtered

    capture_rate = 0.0
    storage_rate = 0.0
    if len(rows) >= 2:
        ordered = sorted(rows, key=lambda r: r.ts)
        dt_hours = (ordered[-1].ts - ordered[0].ts).total_seconds() / 3600.0
        if dt_hours > 0.001:
            photos = sum(max(0, r.photo_count) for r in ordered[1:])
            capture_rate = photos / dt_hours
            delta_sto = ordered[-1].storage_pct - ordered[0].storage_pct
            storage_rate = max(0.0, delta_sto / dt_hours)

    if eff_storage >= 100.0:
        eta_hours: float | None = 0.0
    elif storage_rate > 0.01:
        eta_hours = round((100.0 - eff_storage) / storage_rate, 2)
    else:
        eta_hours = None

    urgency = min(30.0, capture_rate * 1.5 + storage_rate * 3.0)
    score = min(100.0, eff_storage * 0.7 + urgency)
    if eff_storage >= 95.0:
        score = max(score, 95.0)

    return RetrievalPlanItem(
        node_id=node.node_id,
        priority_score=round(score, 2),
        storage_pct=round(node.storage_pct, 2),
        effective_storage_pct=round(eff_storage, 2),
        capture_rate_per_hour=round(capture_rate, 2),
        storage_growth_pct_per_hour=round(storage_rate, 2),
        estimated_hours_until_full=eta_hours,
        battery_pct=round(node.battery_pct, 2),
        lat=node.lat,
        lng=node.lng,
        status=node.status,
        last_heartbeat_at=node.last_heartbeat_at,
        retrieval_reset_at=node.retrieval_reset_at,
    )


async def build_retrieval_plan(db: AsyncSession) -> list[RetrievalPlanItem]:
    nodes_res = await db.execute(select(Node).where(Node.type == "camera"))
    nodes = list(nodes_res.scalars().all())
    if not nodes:
        return []

    items: list[RetrievalPlanItem] = []
    for node in nodes:
        tel_res = await db.execute(
            select(Telemetry)
            .where(Telemetry.node_id == node.node_id)
            .order_by(Telemetry.ts.desc())
            .limit(25)
        )
        rows = list(tel_res.scalars().all())
        items.append(compute_node_plan(node, rows))

    items.sort(key=lambda i: (-i.priority_score, -i.effective_storage_pct, i.node_id))
    return items


async def complete_node_retrieval(
    db: AsyncSession,
    node: Node,
    actor: User,
    notes: str | None = None,
    ip_address: str | None = None,
) -> list[RetrievalPlanItem]:
    now = datetime.now(timezone.utc)
    prev_storage = float(node.storage_pct)
    node.retrieval_reset_at = now
    node.retrieval_baseline_storage_pct = prev_storage

    db.add(
        RetrievalLog(
            node_id=node.node_id,
            completed_by=actor.id,
            previous_storage_pct=prev_storage,
            notes=notes[:255] if notes else None,
            completed_at=now,
        )
    )
    db.add(
        AuditLog(
            actor_user_id=actor.id,
            action="RETRIEVAL_COMPLETED",
            entity_type="node",
            entity_id=node.node_id,
            details_json=json.dumps(
                {"previous_storage_pct": prev_storage, "notes": notes or ""}
            ),
            ip_address=ip_address,
        )
    )
    await db.commit()
    return await build_retrieval_plan(db)
