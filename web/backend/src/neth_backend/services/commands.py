"""Extensible downlink command registry and dispatch service (FR-CMD-01..04)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import secrets
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.db.models import AuditLog, Command, Node, User, new_uuid
from neth_backend.realtime.hub import RealtimeHub
from neth_proto import CommandCode

DownlinkPublisher = Callable[[str, dict[str, Any]], Awaitable[bool]]
ParamValidator = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class CommandSpec:
    name: str
    code: CommandCode
    description: str
    validator: ParamValidator


def _validate_no_params(params: dict[str, Any]) -> dict[str, Any]:
    return {}


def _validate_set_heartbeat(params: dict[str, Any]) -> dict[str, Any]:
    raw = params.get("interval_sec")
    if isinstance(raw, bool) or not isinstance(raw, int) or not (60 <= raw <= 86400):
        raise ValueError("interval_sec must be an integer between 60 and 86400")
    return {"interval_sec": raw}


def _validate_ext_custom(params: dict[str, Any]) -> dict[str, Any]:
    param_hex = str(params.get("param_hex", "")).strip()
    if param_hex:
        try:
            raw = bytes.fromhex(param_hex)
        except ValueError as exc:
            raise ValueError("param_hex must be valid hex") from exc
        if len(raw) > 16:
            raise ValueError("param_hex exceeds 16 bytes")
        return {"param_hex": raw.hex()}
    return {}


class CommandRegistry:
    """Pluggable command specification registry supporting future command expansion."""

    def __init__(self) -> None:
        self._specs: dict[str, CommandSpec] = {}
        self.register(
            "PERMA_SLEEP",
            CommandCode.PERMA_SLEEP,
            "Put camera node into permanent deep sleep until physical reset",
            _validate_no_params,
        )
        self.register(
            "SHUTDOWN",
            CommandCode.SHUTDOWN,
            "Gracefully shut down camera node",
            _validate_no_params,
        )
        self.register(
            "SET_HEARTBEAT",
            CommandCode.SET_HEARTBEAT,
            "Update periodic heartbeat interval in seconds (60..86400)",
            _validate_set_heartbeat,
        )
        self.register(
            "QUERY_STATUS",
            CommandCode.QUERY_STATUS,
            "Request immediate status telemetry packet from target node",
            _validate_no_params,
        )
        self.register(
            "EXT_CUSTOM",
            CommandCode.EXT_CUSTOM,
            "Extensible custom downlink command payload (up to 16 bytes)",
            _validate_ext_custom,
        )

    def register(
        self,
        name: str,
        code: CommandCode,
        description: str,
        validator: ParamValidator,
    ) -> None:
        key = name.strip().upper()
        self._specs[key] = CommandSpec(
            name=key, code=code, description=description, validator=validator
        )

    def list_specs(self) -> list[dict[str, Any]]:
        return [
            {
                "name": s.name,
                "code": int(s.code),
                "description": s.description,
            }
            for s in self._specs.values()
        ]

    def validate(self, name: str, params: dict[str, Any]) -> tuple[CommandSpec, dict[str, Any]]:
        key = name.strip().upper()
        spec = self._specs.get(key)
        if spec is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported command type: {name}",
            )
        try:
            clean_params = spec.validator(params or {})
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=str(exc),
            ) from exc
        return spec, clean_params


async def dispatch_downlink_command(
    db: AsyncSession,
    registry: CommandRegistry,
    node_id: str,
    cmd_type: str,
    params: dict[str, Any],
    gateway_id: str,
    actor: User,
    ip_address: str | None = None,
    publisher: DownlinkPublisher | None = None,
    hub: RealtimeHub | None = None,
) -> Command:
    node_res = await db.execute(select(Node).where(Node.node_id == node_id))
    node = node_res.scalar_one_or_none()
    if node is None:
        raise HTTPException(status_code=404, detail=f"Node {node_id} not found")

    spec, clean_params = registry.validate(cmd_type, params)
    cmd_seq = int(secrets.randbelow(65000)) + 1
    now = datetime.now(timezone.utc)

    cmd = Command(
        id=new_uuid(),
        cmd_seq=cmd_seq,
        node_id=node_id,
        gateway_id=gateway_id,
        type=spec.name,
        payload_json=json.dumps(clean_params),
        status="pending",
        hops=None,
        issued_by=actor.id,
        sent_at=now,
    )
    db.add(cmd)
    db.add(
        AuditLog(
            actor_user_id=actor.id,
            action="COMMAND_DISPATCHED",
            entity_type="command",
            entity_id=cmd.id,
            details_json=json.dumps(
                {
                    "node_id": node_id,
                    "gateway_id": gateway_id,
                    "type": spec.name,
                    "cmd_seq": cmd_seq,
                    "params": clean_params,
                }
            ),
            ip_address=ip_address,
        )
    )
    await db.commit()
    await db.refresh(cmd)

    mqtt_payload = {
        "command_id": cmd.id,
        "nid": node_id,
        "cmd_type": spec.name,
        "cmd_seq": cmd_seq,
        "rtc": int(now.timestamp()),
        "params": clean_params,
        "param_hex": clean_params.get("param_hex", ""),
    }
    if publisher is not None:
        delivered = await publisher(f"neth/v1/downlink/{gateway_id}", mqtt_payload)
        if not delivered:
            cmd.status = "failed"
            await db.commit()
            await db.refresh(cmd)

    if hub is not None:
        hub.publish(
            "command_update",
            {
                "id": cmd.id,
                "node_id": cmd.node_id,
                "cmd_seq": cmd.cmd_seq,
                "type": cmd.type,
                "status": cmd.status,
                "hops": cmd.hops,
                "sent_at": cmd.sent_at.isoformat(),
            },
        )
    return cmd
