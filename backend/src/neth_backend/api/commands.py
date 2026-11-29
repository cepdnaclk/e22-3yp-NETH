"""Downlink command REST endpoints (FR-CMD-01..04)."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.db.models import Command, User
from neth_backend.security.middleware import client_ip_from_request
from neth_backend.security.rbac import get_db, require_ranger_or_admin
from neth_backend.services.commands import dispatch_downlink_command

router = APIRouter(prefix="/commands", tags=["commands"])


class CommandCreateRequest(BaseModel):
    node_id: str = Field(..., pattern=r"^[A-Za-z0-9_-]{1,16}$")
    type: str = Field(..., min_length=2, max_length=32)
    params: dict[str, Any] = Field(default_factory=dict)
    gateway_id: str = Field(default="GW-01", pattern=r"^[A-Za-z0-9_-]{1,32}$")


def _cmd_to_dict(c: Command) -> dict[str, Any]:
    return {
        "id": c.id,
        "cmd_seq": c.cmd_seq,
        "node_id": c.node_id,
        "gateway_id": c.gateway_id,
        "type": c.type,
        "params": json.loads(c.payload_json or "{}"),
        "status": c.status,
        "hops": c.hops,
        "issued_by": c.issued_by,
        "sent_at": c.sent_at.isoformat(),
        "ack_at": c.ack_at.isoformat() if c.ack_at else None,
    }


@router.get("/supported")
async def list_supported_commands(
    request: Request,
    _user: Annotated[User, Depends(require_ranger_or_admin)],
) -> list[dict[str, Any]]:
    return request.app.state.command_registry.list_specs()


@router.get("")
async def list_commands(
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    node_id: str | None = Query(default=None),
    cmd_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, Any]]:
    stmt = select(Command).order_by(Command.sent_at.desc()).limit(limit)
    if node_id:
        stmt = stmt.where(Command.node_id == node_id)
    if cmd_status:
        stmt = stmt.where(Command.status == cmd_status)
    res = await db.execute(stmt)
    return [_cmd_to_dict(c) for c in res.scalars().all()]


@router.post("", status_code=status.HTTP_201_CREATED)
async def send_command(
    request: Request,
    payload: CommandCreateRequest,
    user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    cmd = await dispatch_downlink_command(
        db=db,
        registry=request.app.state.command_registry,
        node_id=payload.node_id,
        cmd_type=payload.type,
        params=payload.params,
        gateway_id=payload.gateway_id,
        actor=user,
        ip_address=client_ip_from_request(request),
        publisher=request.app.state.downlink_publisher,
        hub=request.app.state.realtime_hub,
    )
    return _cmd_to_dict(cmd)
