"""Alert feed and Ranger acknowledgement audit endpoints (FR-DET-02..04)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.db.models import Alert, AuditLog, User
from neth_backend.security.middleware import client_ip_from_request
from neth_backend.security.rbac import get_db, require_ranger_or_admin

router = APIRouter(prefix="/alerts", tags=["alerts"])


@router.get("")
async def list_alerts(
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    acknowledged: bool | None = Query(default=None),
    alert_type: str | None = Query(default=None),
    node_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, Any]]:
    stmt = (
        select(Alert, User.email)
        .outerjoin(User, Alert.ack_by == User.id)
        .order_by(Alert.created_at.desc())
        .limit(limit)
    )
    if acknowledged is True:
        stmt = stmt.where(Alert.ack_at.is_not(None))
    elif acknowledged is False:
        stmt = stmt.where(Alert.ack_at.is_(None))
    if alert_type:
        stmt = stmt.where(Alert.type == alert_type)
    if node_id:
        stmt = stmt.where(Alert.node_id == node_id)

    res = await db.execute(stmt)
    return [
        {
            "id": a.id,
            "node_id": a.node_id,
            "gateway_id": a.gateway_id,
            "type": a.type,
            "severity": a.severity,
            "message": a.message,
            "created_at": a.created_at.isoformat(),
            "ack_by": a.ack_by,
            "ack_by_email": ack_email,
            "ack_at": a.ack_at.isoformat() if a.ack_at else None,
        }
        for a, ack_email in res.all()
    ]


@router.post("/{alert_id}/acknowledge")
async def acknowledge_alert(
    request: Request,
    alert_id: int,
    user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    res = await db.execute(select(Alert).where(Alert.id == alert_id))
    alert = res.scalar_one_or_none()
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")

    if alert.ack_at is None:
        alert.ack_by = user.id
        alert.ack_at = datetime.now(timezone.utc)
        db.add(
            AuditLog(
                actor_user_id=user.id,
                action="ALERT_ACKNOWLEDGED",
                entity_type="alert",
                entity_id=str(alert.id),
                details_json=json.dumps(
                    {"node_id": alert.node_id, "type": alert.type, "severity": alert.severity}
                ),
                ip_address=client_ip_from_request(request),
            )
        )
        await db.commit()
        await db.refresh(alert)

        request.app.state.realtime_hub.publish(
            "alert_ack",
            {
                "id": alert.id,
                "ack_by": alert.ack_by,
                "ack_by_email": user.email,
                "ack_at": alert.ack_at.isoformat(),
            },
        )

    return {
        "id": alert.id,
        "ack_by": alert.ack_by,
        "ack_at": alert.ack_at.isoformat() if alert.ack_at else None,
    }
