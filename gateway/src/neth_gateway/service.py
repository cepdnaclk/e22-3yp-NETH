"""Main gateway orchestration service (FR-GW-01..06, FR-BUF-01..03)."""

from __future__ import annotations

import asyncio
import base64
from contextlib import suppress
from datetime import datetime, timezone
import json
import struct
import time
from typing import Any

from neth_proto import (
    COMMAND_NAME_TO_CODE,
    CommandAckPacket,
    CommandCode,
    DownlinkCommandPacket,
    ProtocolValidationError,
    ReplayWindow,
    decode_uplink,
    encode_downlink_command,
)

from .buffer import OfflineBuffer
from .config import GatewaySettings
from .hal import RadioFrame, RadioTransport
from .mqtt_bridge import MqttBridge, MqttTransport


class GatewayService:
    """Coordinates LoRa reception, validation/quarantine, MQTT bridge, and downlink."""

    def __init__(
        self,
        settings: GatewaySettings,
        radio: RadioTransport,
        mqtt_transport: MqttTransport,
        buffer: OfflineBuffer,
    ) -> None:
        self._settings = settings
        self._radio = radio
        self._mqtt = mqtt_transport
        self.buffer = buffer
        self._bridge = MqttBridge(mqtt_transport, buffer)
        self._replay_window = ReplayWindow()

        self._started_at = time.monotonic()
        self._rx_ok_count = 0
        self._rx_quarantine_count = 0
        self._downlink_count = 0
        self._running = False
        self._tasks: list[asyncio.Task[None]] = []

        self._mqtt.set_message_handler(self.handle_downlink_message)

    @property
    def uplink_topic(self) -> str:
        return f"neth/v1/uplink/{self._settings.gateway_id}"

    @property
    def quarantine_topic(self) -> str:
        return f"neth/v1/quarantine/{self._settings.gateway_id}"

    @property
    def health_topic(self) -> str:
        return f"neth/v1/gateway/{self._settings.gateway_id}/health"

    @property
    def command_ack_topic(self) -> str:
        return f"neth/v1/command_ack/{self._settings.gateway_id}"

    async def start(self) -> None:
        self._running = True
        await self._mqtt.connect()
        await self._radio.start()
        self._tasks = [
            asyncio.create_task(self._radio_rx_loop()),
            asyncio.create_task(self._housekeeping_loop()),
        ]

    async def stop(self) -> None:
        self._running = False
        await self._radio.stop()
        for t in self._tasks:
            t.cancel()
            with suppress(asyncio.CancelledError):
                await t
        self._tasks.clear()
        await self._mqtt.disconnect()

    async def _radio_rx_loop(self) -> None:
        async for frame in self._radio.receive():
            if not self._running:
                break
            await self.process_radio_frame(frame)

    async def _housekeeping_loop(self) -> None:
        while self._running:
            await self._bridge.drain_buffer()
            await self.emit_health()
            await asyncio.sleep(self._settings.health_interval_sec)

    async def process_radio_frame(self, frame: RadioFrame) -> str:
        """Validate one LoRa frame and publish/buffer or quarantine it."""
        received_iso = frame.received_at.astimezone(timezone.utc).isoformat()
        try:
            packet = decode_uplink(
                frame.raw,
                fleet_secret=self._settings.fleet_secret_bytes,
                allow_unsigned_json=self._settings.allow_dev_json,
                replay_window=self._replay_window,
            )
        except ProtocolValidationError as exc:
            self._rx_quarantine_count += 1
            quarantine_payload: dict[str, Any] = {
                "gateway_id": self._settings.gateway_id,
                "gateway_received_at": received_iso,
                "error_reason": exc.reason,
                "raw_b64": base64.b64encode(frame.raw[:128]).decode("ascii"),
                "rssi_dbm": frame.rssi_dbm,
                "snr_db": frame.snr_db,
            }
            await self._bridge.publish_or_buffer(
                self.quarantine_topic,
                quarantine_payload,
                device_rtc=int(frame.received_at.timestamp()),
                gateway_received_at=received_iso,
            )
            return "quarantined"

        self._rx_ok_count += 1
        envelope: dict[str, Any] = {
            **packet.to_dict(),
            "gateway_id": self._settings.gateway_id,
            "gateway_received_at": received_iso,
            "rssi_dbm": frame.rssi_dbm,
            "snr_db": frame.snr_db,
            "spreading_factor": frame.spreading_factor,
            "band_mhz": frame.band_mhz,
            "replayed": False,
        }
        topic = (
            self.command_ack_topic
            if isinstance(packet, CommandAckPacket)
            else self.uplink_topic
        )
        await self._bridge.publish_or_buffer(
            topic,
            envelope,
            device_rtc=packet.rtc,
            gateway_received_at=received_iso,
        )
        return "accepted"

    async def handle_downlink_message(self, topic: str, payload: bytes) -> bool:
        """Decode backend downlink JSON command and transmit binary LoRa command (FR-GW-05)."""
        try:
            data = json.loads(payload.decode("utf-8"))
            nid = str(data["nid"])
            cmd_name = str(data["cmd_type"]).upper()
            cmd_code = COMMAND_NAME_TO_CODE.get(cmd_name, CommandCode.EXT_CUSTOM)
            cmd_seq = int(data["cmd_seq"]) & 0xFFFF
            rtc = int(data.get("rtc") or int(time.time()))
            param_bytes = b""
            params = data.get("params") or {}
            if cmd_code == CommandCode.SET_HEARTBEAT and "interval_sec" in params:
                param_bytes = struct.pack(">H", int(params["interval_sec"]))
            elif "param_hex" in data and data["param_hex"]:
                param_bytes = bytes.fromhex(str(data["param_hex"]))

            pkt = DownlinkCommandPacket(
                nid=nid,
                cmd_code=cmd_code,
                cmd_seq=cmd_seq,
                rtc=rtc,
                param_bytes=param_bytes,
            )
            raw_cmd = encode_downlink_command(pkt, self._settings.fleet_secret_bytes)
        except Exception:
            return False

        sent = await self._radio.transmit(nid, raw_cmd)
        if sent:
            self._downlink_count += 1
        return sent

    async def flush_offline_buffer(self) -> int:
        return await self._bridge.drain_buffer()

    def get_health_snapshot(self) -> dict[str, Any]:
        metrics = self._radio.get_radio_metrics()
        return {
            "gateway_id": self._settings.gateway_id,
            "ts": datetime.now(timezone.utc).isoformat(),
            "mqtt_connected": self._bridge.is_connected,
            "buffer_depth": self.buffer.depth(),
            "uplink_buffer_depth": self.buffer.uplink_depth(),
            "image_buffer_depth": self.buffer.image_depth(),
            "rx_ok_count": self._rx_ok_count,
            "rx_quarantine_count": self._rx_quarantine_count,
            "downlink_count": self._downlink_count,
            "uptime_sec": round(time.monotonic() - self._started_at, 2),
            **metrics,
        }

    async def emit_health(self) -> bool:
        snapshot = self.get_health_snapshot()
        return await self._bridge.publish_or_buffer(
            self.health_topic,
            snapshot,
            device_rtc=int(time.time()),
            gateway_received_at=snapshot["ts"],
        )
