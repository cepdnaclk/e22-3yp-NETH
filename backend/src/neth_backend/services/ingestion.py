"""Telemetry, detection, quarantine, alert, and gateway health ingestion (FR-ING-01..06, FR-DET-01..04)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.config import BackendSettings
from neth_backend.db.models import (
    Alert,
    Command,
    Detection,
    GatewayStatus,
    Node,
    QuarantinedMessage,
    Telemetry,
)
from neth_backend.realtime.hub import RealtimeHub

from .planner import compute_node_plan
from .policies import get_effective_policies


def _parse_utc_datetime(value: Any) -> datetime:
    if isinstance(value, bool):
        raise ValueError("Timestamp cannot be boolean")
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)) or float(value) < 0:
            raise ValueError("Invalid epoch timestamp")
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    if isinstance(value, str):
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    raise ValueError(f"Unsupported timestamp format: {value!r}")


class _Bme280In(BaseModel):
    temp_c: float | None = Field(default=None, ge=-40.0, le=85.0)
    humidity_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    pressure_hpa: float | None = Field(default=None, ge=0.0, le=1200.0)


class _HeartbeatIn(BaseModel):
    nid: str = Field(..., pattern=r"^[A-Za-z0-9_-]{1,16}$")
    type: str
    rtc: int | float | str
    batt: float = Field(..., ge=0.0, le=100.0)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    sto: float = Field(..., ge=0.0, le=100.0)
    pcnt: int = Field(..., ge=0, le=65535)
    bme280: _Bme280In = Field(default_factory=_Bme280In)
    hops: int = Field(default=0, ge=0, le=15)
    gateway_id: str = Field(default="GW-01", pattern=r"^[A-Za-z0-9_-]{1,32}$")
    gateway_received_at: int | float | str | None = None
    rssi_dbm: float | None = None
    snr_db: float | None = None

    @field_validator("batt", "lat", "lng", "sto")
    @classmethod
    def _finite_float(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("Non-finite float value")
        return v


class _DetectionIn(BaseModel):
    nid: str = Field(..., pattern=r"^[A-Za-z0-9_-]{1,16}$")
    type: str
    rtc: int | float | str
    label: str = Field(..., min_length=1, max_length=64)
    conf: float = Field(..., ge=0.0, le=1.0)
    batt: float | None = Field(default=None, ge=0.0, le=100.0)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    sto: float | None = Field(default=None, ge=0.0, le=100.0)
    hops: int = Field(default=0, ge=0, le=15)
    gateway_id: str = Field(default="GW-01", pattern=r"^[A-Za-z0-9_-]{1,32}$")
    gateway_received_at: int | float | str | None = None
    rssi_dbm: float | None = None
    snr_db: float | None = None

    @field_validator("label")
    @classmethod
    def _clean_label(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned or any(ord(c) < 32 or ord(c) == 127 for c in cleaned):
            raise ValueError("Invalid label characters")
        return cleaned


def _extract_gateway_id_from_topic(topic: str, fallback: str = "GW-01") -> str:
    parts = [p for p in topic.split("/") if p]
    if topic.startswith("neth/v1/gateway/") and len(parts) >= 4:
        return parts[3][:32]
    if len(parts) >= 4:
        return parts[3][:32]
    return fallback


async def _quarantine(
    db: AsyncSession,
    gateway_id: str,
    topic: str,
    raw_text: str,
    reason: str,
) -> QuarantinedMessage:
    q = QuarantinedMessage(
        gateway_id=gateway_id[:32],
        topic=topic[:128],
        raw_payload=raw_text[:8192],
        error_reason=reason[:255],
    )
    db.add(q)
    await db.commit()
    await db.refresh(q)
    return q


async def _upsert_node(
    db: AsyncSession,
    node_id: str,
    gw_ts: datetime,
    lat: float | None = None,
    lng: float | None = None,
    batt: float | None = None,
    sto: float | None = None,
) -> Node:
    res = await db.execute(select(Node).where(Node.node_id == node_id))
    node = res.scalar_one_or_none()
    if node is None:
        try:
            async with db.begin_nested():
                node = Node(
                    node_id=node_id,
                    type="camera",
                    lat=lat if lat is not None else 0.0,
                    lng=lng if lng is not None else 0.0,
                    status="online",
                    battery_pct=batt if batt is not None else 100.0,
                    storage_pct=sto if sto is not None else 0.0,
                    last_heartbeat_at=gw_ts,
                )
                db.add(node)
                await db.flush()
            return node
        except IntegrityError:
            res = await db.execute(select(Node).where(Node.node_id == node_id))
            node = res.scalar_one()

    if node.last_heartbeat_at is None or gw_ts >= node.last_heartbeat_at:
        node.status = "online"
        node.last_heartbeat_at = gw_ts
        if lat is not None and lng is not None:
            node.lat = lat
            node.lng = lng
        if batt is not None:
            node.battery_pct = batt
        if sto is not None:
            if (
                node.retrieval_reset_at is not None
                and sto < node.retrieval_baseline_storage_pct
            ):
                node.retrieval_baseline_storage_pct = 0.0
            node.storage_pct = sto
    return node


async def _raise_dedup_health_alert(
    db: AsyncSession,
    node_id: str | None,
    gateway_id: str | None,
    alert_type: str,
    severity: str,
    message: str,
    hub: RealtimeHub | None = None,
) -> Alert | None:
    stmt = select(Alert).where(Alert.type == alert_type, Alert.ack_at.is_(None))
    if node_id is not None:
        stmt = stmt.where(Alert.node_id == node_id)
    if gateway_id is not None:
        stmt = stmt.where(Alert.gateway_id == gateway_id)
    existing = await db.execute(stmt.limit(1))
    if existing.scalar_one_or_none() is not None:
        return None

    alert = Alert(
        node_id=node_id,
        gateway_id=gateway_id,
        type=alert_type,
        severity=severity,
        message=message[:255],
    )
    db.add(alert)
    await db.flush()
    if hub is not None:
        hub.publish(
            "alert",
            {
                "id": alert.id,
                "node_id": alert.node_id,
                "gateway_id": alert.gateway_id,
                "type": alert.type,
                "severity": alert.severity,
                "message": alert.message,
                "created_at": alert.created_at.isoformat(),
            },
        )
    return alert


async def ingest_mqtt_message(
    db: AsyncSession,
    topic: str,
    raw_payload: bytes | str | dict[str, Any],
    settings: BackendSettings,
    hub: RealtimeHub | None = None,
) -> dict[str, Any]:
    """Process one MQTT message (uplink, quarantine, gateway health, or command ack)."""
    now = datetime.now(timezone.utc)
    topic_gw = _extract_gateway_id_from_topic(topic)

    if isinstance(raw_payload, dict):
        data: Any = raw_payload
        raw_text = json.dumps(raw_payload, default=str)
    else:
        if isinstance(raw_payload, bytes):
            try:
                raw_text = raw_payload.decode("utf-8")
            except UnicodeDecodeError as exc:
                q = await _quarantine(
                    db, topic_gw, topic, repr(raw_payload), f"Invalid UTF-8: {exc}"
                )
                return {"status": "quarantined", "quarantine_id": q.id}
        else:
            raw_text = raw_payload

        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            q = await _quarantine(
                db, topic_gw, topic, raw_text, f"Malformed JSON: {exc.msg}"
            )
            return {"status": "quarantined", "quarantine_id": q.id}

    if not isinstance(data, dict):
        q = await _quarantine(db, topic_gw, topic, raw_text, "Payload is not a JSON object")
        return {"status": "quarantined", "quarantine_id": q.id}

    # 1. Explicit gateway quarantine messages (FR-ING-02)
    if topic.startswith("neth/v1/quarantine/"):
        q = await _quarantine(
            db,
            str(data.get("gateway_id") or topic_gw),
            topic,
            raw_text,
            str(data.get("error_reason") or "Gateway frame validation failure"),
        )
        return {"status": "quarantined", "quarantine_id": q.id}

    # 2. Gateway health telemetry (FR-GW-04, FR-GW-06, FR-BUF-03, FR-ADM-03)
    if topic.startswith("neth/v1/gateway/") and topic.endswith("/health"):
        gw_id = str(data.get("gateway_id") or topic_gw)[:32]
        gw_ts = _parse_utc_datetime(data["ts"]) if data.get("ts") else now
        lag_ms = max(0.0, (now - gw_ts).total_seconds() * 1000.0)
        res = await db.execute(
            select(GatewayStatus).where(GatewayStatus.gateway_id == gw_id)
        )
        gw = res.scalar_one_or_none()
        if gw is None:
            gw = GatewayStatus(gateway_id=gw_id)
            db.add(gw)
        gw.last_seen_at = now
        gw.buffer_depth = int(data.get("buffer_depth", 0))
        gw.broker_lag_ms = round(lag_ms, 2)
        gw.rssi_dbm = data.get("rssi_dbm")
        gw.snr_db = data.get("snr_db")
        gw.spreading_factor = data.get("spreading_factor")
        gw.band_mhz = data.get("band_mhz")
        gw.rx_ok_count = int(data.get("rx_ok_count", 0))
        gw.rx_quarantine_count = int(data.get("rx_quarantine_count", 0))
        await db.commit()
        if hub is not None:
            hub.publish(
                "gateway_status",
                {
                    "gateway_id": gw.gateway_id,
                    "buffer_depth": gw.buffer_depth,
                    "broker_lag_ms": gw.broker_lag_ms,
                    "rssi_dbm": gw.rssi_dbm,
                    "snr_db": gw.snr_db,
                    "spreading_factor": gw.spreading_factor,
                    "band_mhz": gw.band_mhz,
                    "last_seen_at": gw.last_seen_at.isoformat(),
                },
            )
        return {"status": "gateway_health", "gateway_id": gw_id}

    # 3. Downlink command acknowledgement (FR-CMD-03)
    if topic.startswith("neth/v1/command_ack/"):
        nid = str(data.get("nid", ""))
        cmd_seq = data.get("cmd_seq")
        cmd_status = str(data.get("status") or ("applied" if data.get("status_code") == 1 else "failed"))
        hops = int(data.get("hops", 0))
        res = await db.execute(
            select(Command)
            .where(
                Command.node_id == nid,
                Command.cmd_seq == cmd_seq,
                Command.status == "pending",
            )
            .order_by(Command.sent_at.desc())
            .limit(1)
        )
        cmd = res.scalar_one_or_none()
        if cmd is None:
            q = await _quarantine(
                db, topic_gw, topic, raw_text, f"Unmatched CMD_ACK for {nid} seq={cmd_seq}"
            )
            return {"status": "quarantined", "quarantine_id": q.id}

        cmd.status = "applied" if cmd_status == "applied" else "failed"
        cmd.hops = hops
        cmd.ack_at = now

        if cmd.status == "applied":
            node_res = await db.execute(select(Node).where(Node.node_id == nid))
            node = node_res.scalar_one_or_none()
            if node is not None:
                if cmd.type in ("PERMA_SLEEP", "SHUTDOWN"):
                    node.status = "sleeping"
                elif cmd.type == "SET_HEARTBEAT":
                    try:
                        params = json.loads(cmd.payload_json)
                        if "interval_sec" in params:
                            node.heartbeat_cadence_sec = int(params["interval_sec"])
                    except Exception:
                        pass
        await db.commit()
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
                    "ack_at": cmd.ack_at.isoformat(),
                },
            )
        return {"status": "command_ack", "command_id": cmd.id, "command_status": cmd.status}

    # 4. Uplink Heartbeat or Detection packets (FR-ING-01..05)
    pkt_type = data.get("type")
    policies = await get_effective_policies(db, settings)

    if pkt_type == "TELEMETRY_HEARTBEAT":
        try:
            hb = _HeartbeatIn.model_validate(data)
            device_ts = _parse_utc_datetime(hb.rtc)
            gw_ts = (
                _parse_utc_datetime(hb.gateway_received_at)
                if hb.gateway_received_at is not None
                else now
            )
        except (ValidationError, ValueError) as exc:
            q = await _quarantine(db, topic_gw, topic, raw_text, f"Invalid heartbeat: {exc}")
            return {"status": "quarantined", "quarantine_id": q.id}

        node = await _upsert_node(
            db, hb.nid, gw_ts, lat=hb.lat, lng=hb.lng, batt=hb.batt, sto=hb.sto
        )
        tel = Telemetry(
            node_id=hb.nid,
            ts=device_ts,
            gateway_received_at=gw_ts,
            ingested_at=now,
            battery_pct=hb.batt,
            storage_pct=hb.sto,
            lat=hb.lat,
            lng=hb.lng,
            temp_c=hb.bme280.temp_c,
            humidity_pct=hb.bme280.humidity_pct,
            pressure_hpa=hb.bme280.pressure_hpa,
            photo_count=hb.pcnt,
            hops=hb.hops,
            rssi_dbm=hb.rssi_dbm,
            snr_db=hb.snr_db,
        )
        db.add(tel)

        if hb.batt <= float(policies["low_battery_pct"]):
            sev = (
                "critical"
                if hb.batt <= float(policies["critical_battery_pct"])
                else "warning"
            )
            await _raise_dedup_health_alert(
                db,
                hb.nid,
                None,
                "LOW_BATTERY",
                sev,
                f"Node {hb.nid} battery at {hb.batt:.0f}%",
                hub=hub,
            )
        if hb.sto >= float(policies["high_storage_pct"]):
            sev = "critical" if hb.sto >= 95.0 else "warning"
            await _raise_dedup_health_alert(
                db,
                hb.nid,
                None,
                "STORAGE_NEAR_FULL",
                sev,
                f"Node {hb.nid} SD storage at {hb.sto:.0f}%",
                hub=hub,
            )

        await db.commit()

        tel_res = await db.execute(
            select(Telemetry)
            .where(Telemetry.node_id == hb.nid)
            .order_by(Telemetry.ts.desc())
            .limit(25)
        )
        plan_item = compute_node_plan(node, list(tel_res.scalars().all()))

        if hub is not None:
            hub.publish(
                "telemetry",
                {
                    "node_id": hb.nid,
                    "ts": device_ts.isoformat(),
                    "battery_pct": hb.batt,
                    "storage_pct": hb.sto,
                    "lat": hb.lat,
                    "lng": hb.lng,
                    "temp_c": hb.bme280.temp_c,
                    "humidity_pct": hb.bme280.humidity_pct,
                    "pressure_hpa": hb.bme280.pressure_hpa,
                    "photo_count": hb.pcnt,
                    "status": node.status,
                },
            )
            hub.publish("planner_update", plan_item.to_dict())

        return {"status": "ingested", "kind": "TELEMETRY_HEARTBEAT", "node_id": hb.nid}

    if pkt_type == "DETECTION_EVENT":
        try:
            det_in = _DetectionIn.model_validate(data)
            device_ts = _parse_utc_datetime(det_in.rtc)
            gw_ts = (
                _parse_utc_datetime(det_in.gateway_received_at)
                if det_in.gateway_received_at is not None
                else now
            )
        except (ValidationError, ValueError) as exc:
            q = await _quarantine(db, topic_gw, topic, raw_text, f"Invalid detection: {exc}")
            return {"status": "quarantined", "quarantine_id": q.id}

        node = await _upsert_node(
            db,
            det_in.nid,
            gw_ts,
            lat=det_in.lat,
            lng=det_in.lng,
            batt=det_in.batt,
            sto=det_in.sto,
        )
        det = Detection(
            node_id=det_in.nid,
            ts=device_ts,
            gateway_received_at=gw_ts,
            ingested_at=now,
            label=det_in.label,
            confidence=det_in.conf,
            hops=det_in.hops,
            rssi_dbm=det_in.rssi_dbm,
            snr_db=det_in.snr_db,
        )
        db.add(det)
        await db.flush()

        # FR-ING-05: every detection is a real-time alertable record
        alert = Alert(
            node_id=det_in.nid,
            gateway_id=None,
            type="DETECTION",
            severity="info",
            message=f"{det_in.label} detected at {det_in.nid} ({det_in.conf * 100:.0f}%)",
        )
        db.add(alert)

        if det_in.batt is not None and det_in.batt <= float(policies["low_battery_pct"]):
            sev = (
                "critical"
                if det_in.batt <= float(policies["critical_battery_pct"])
                else "warning"
            )
            await _raise_dedup_health_alert(
                db,
                det_in.nid,
                None,
                "LOW_BATTERY",
                sev,
                f"Node {det_in.nid} battery at {det_in.batt:.0f}%",
                hub=hub,
            )

        await db.commit()
        await db.refresh(det)
        await db.refresh(alert)

        if hub is not None:
            hub.publish(
                "detection",
                {
                    "id": det.id,
                    "node_id": det.node_id,
                    "label": det.label,
                    "confidence": det.confidence,
                    "ts": det.ts.isoformat(),
                    "ingested_at": det.ingested_at.isoformat(),
                    "lat": node.lat,
                    "lng": node.lng,
                    "battery_pct": node.battery_pct,
                    "storage_pct": node.storage_pct,
                    "hops": det.hops,
                },
            )
            hub.publish(
                "alert",
                {
                    "id": alert.id,
                    "node_id": alert.node_id,
                    "type": alert.type,
                    "severity": alert.severity,
                    "message": alert.message,
                    "created_at": alert.created_at.isoformat(),
                },
            )
        return {
            "status": "ingested",
            "kind": "DETECTION_EVENT",
            "detection_id": det.id,
            "node_id": det.node_id,
        }

    q = await _quarantine(
        db, topic_gw, topic, raw_text, f"Unknown packet type: {pkt_type!r}"
    )
    return {"status": "quarantined", "quarantine_id": q.id}


async def sweep_stale_nodes_and_gateways(
    db: AsyncSession,
    settings: BackendSettings,
    hub: RealtimeHub | None = None,
    now_override: datetime | None = None,
) -> dict[str, int]:
    """Mark nodes offline after 3 missed cadence periods and flag silent gateways (FR-ING-06, FR-DET-02)."""
    now = now_override or datetime.now(timezone.utc)
    policies = await get_effective_policies(db, settings)
    default_cadence = int(policies["heartbeat_cadence_sec"])
    gateway_stale_sec = int(policies["gateway_stale_sec"])

    offline_marked = 0
    gateway_alerts = 0

    nodes_res = await db.execute(select(Node).where(Node.status == "online"))
    for node in nodes_res.scalars().all():
        if node.last_heartbeat_at is None:
            continue
        cadence = node.heartbeat_cadence_sec or default_cadence
        if (now - node.last_heartbeat_at).total_seconds() > 3 * cadence:
            node.status = "offline"
            offline_marked += 1
            await _raise_dedup_health_alert(
                db,
                node.node_id,
                None,
                "MISSED_HEARTBEAT",
                "warning",
                f"Node {node.node_id} missed 3 heartbeat intervals ({3 * cadence}s)",
                hub=hub,
            )
            if hub is not None:
                hub.publish(
                    "node_status",
                    {
                        "node_id": node.node_id,
                        "status": "offline",
                        "last_heartbeat_at": node.last_heartbeat_at.isoformat(),
                    },
                )

    gw_res = await db.execute(select(GatewayStatus))
    for gw in gw_res.scalars().all():
        if (now - gw.last_seen_at).total_seconds() > gateway_stale_sec:
            created = await _raise_dedup_health_alert(
                db,
                None,
                gw.gateway_id,
                "GATEWAY_OFFLINE",
                "critical",
                f"Gateway {gw.gateway_id} stopped relaying health updates",
                hub=hub,
            )
            if created is not None:
                gateway_alerts += 1

    await db.commit()
    return {"nodes_marked_offline": offline_marked, "gateway_alerts": gateway_alerts}
