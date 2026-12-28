"""Integration tests for GatewayService: live MQTT, offline replay, radio metrics, downlink, and SD ingestion."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
import json
from pathlib import Path
import struct

import httpx
import pytest

from neth_backend.config import BackendSettings
from neth_backend.main import create_app
from neth_gateway.buffer import OfflineBuffer
from neth_gateway.config import GatewaySettings
from neth_gateway.hal import RadioFrame, SimulatedMeshTransport
from neth_gateway.media_ingest import RemovableMediaWatcher, create_gateway_local_app
from neth_gateway.mqtt_bridge import HttpBackendTransport
from neth_gateway.service import GatewayService
from neth_proto import (
    ClimateReading,
    CommandAckPacket,
    DetectionPacket,
    HeartbeatPacket,
    encode_detection,
    encode_heartbeat,
)
from tests.conftest import FLEET_SECRET


pytestmark = pytest.mark.integration


class FakeMqttTransport:
    def __init__(self, connected: bool = True) -> None:
        self._connected = connected
        self.published: list[tuple[str, dict]] = []
        self._handler: Callable[[str, bytes], Awaitable[None]] | None = None

    @property
    def is_connected(self) -> bool:
        return self._connected

    def set_online(self, online: bool) -> None:
        self._connected = online

    async def connect(self) -> None:
        pass

    async def disconnect(self) -> None:
        self._connected = False

    async def publish(self, topic: str, payload: bytes, qos: int = 1) -> bool:
        if not self._connected:
            return False
        self.published.append((topic, json.loads(payload.decode("utf-8"))))
        return True

    def set_message_handler(self, handler: Callable[[str, bytes], Awaitable[None]]) -> None:
        self._handler = handler

    async def deliver_downlink(self, topic: str, payload: dict) -> None:
        assert self._handler is not None
        await self._handler(topic, json.dumps(payload).encode("utf-8"))


def _make_settings(tmp_path: Path) -> GatewaySettings:
    return GatewaySettings(
        gateway_id="GW-01",
        fleet_secret=FLEET_SECRET.decode("utf-8"),
        buffer_db_path=tmp_path / "gw.db",
        media_watch_dir=tmp_path / "sd_watch",
        media_staging_dir=tmp_path / "staging",
        local_api_token="station-secret-token",
    )


async def test_gateway_offline_buffering_and_zero_loss_replay(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    buf = OfflineBuffer(settings.buffer_db_path)
    mqtt = FakeMqttTransport(connected=False)
    sim = SimulatedMeshTransport(FLEET_SECRET, node_count=2, auto_generate=False)
    svc = GatewayService(settings, sim, mqtt, buf)

    try:
        # 5 packets arrive while internet is offline (FR-BUF-01)
        for seq in range(1, 6):
            pkt = HeartbeatPacket(
                nid="CAM-001",
                rtc=1_794_320_000 + seq * 10,
                batt=85 - seq,
                lat=7.25,
                lng=80.59,
                sto=20 + seq,
                pcnt=seq,
                bme280=ClimateReading(temp_c=26.5),
                seq=seq,
                hops=1,
            )
            res = await svc.process_radio_frame(
                RadioFrame(
                    raw=encode_heartbeat(pkt, FLEET_SECRET),
                    rssi_dbm=-81.0,
                    snr_db=7.0,
                    spreading_factor=9,
                    band_mhz=923.0,
                    received_at=datetime(2026, 11, 29, 10, 0, seq, tzinfo=timezone.utc),
                )
            )
            assert res == "accepted"

        assert buf.uplink_depth() == 5
        assert len(mqtt.published) == 0

        # Internet returns -> FIFO replay preserves device rtc & gateway_received_at (FR-BUF-02)
        mqtt.set_online(True)
        drained = await svc.flush_offline_buffer()
        assert drained == 5
        assert buf.uplink_depth() == 0
        assert len(mqtt.published) == 5
        assert [msg["seq"] for _, msg in mqtt.published] == [1, 2, 3, 4, 5]
        assert all(msg["replayed"] is True for _, msg in mqtt.published)
        assert mqtt.published[0][1]["rtc"] == 1_794_320_010
        assert mqtt.published[0][1]["gateway_received_at"].startswith("2026-11-29T10:00:01")
    finally:
        buf.close()


async def test_gateway_downlink_command_and_health_metrics(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    buf = OfflineBuffer(settings.buffer_db_path)
    mqtt = FakeMqttTransport(connected=True)
    sim = SimulatedMeshTransport(FLEET_SECRET, node_count=3, auto_generate=False)
    svc = GatewayService(settings, sim, mqtt, buf)

    await sim.start()
    try:
        sent = await mqtt.deliver_downlink(
            "neth/v1/downlink/GW-01",
            {
                "nid": "CAM-003",
                "cmd_type": "SET_HEARTBEAT",
                "cmd_seq": 77,
                "rtc": 1_794_320_999,
                "params": {"interval_sec": 300},
            },
        )
        assert len(sim.transmitted_frames) == 1
        assert sim.nodes["CAM-003"].heartbeat_sec == 300

        # Process the ACK generated by SimulatedMeshTransport
        async for frame in sim.receive():
            assert await svc.process_radio_frame(frame) == "accepted"
            break

        assert await svc.emit_health() is True
        ack_msgs = [m for t, m in mqtt.published if t.startswith("neth/v1/command_ack")]
        health_msgs = [m for t, m in mqtt.published if t.endswith("/health")]
        assert len(ack_msgs) == 1
        assert ack_msgs[0]["cmd_seq"] == 77
        assert ack_msgs[0]["status"] == "applied"
        assert ack_msgs[0]["hops"] == 3
        assert len(health_msgs) == 1
        assert health_msgs[0]["spreading_factor"] == 9
        assert health_msgs[0]["band_mhz"] == pytest.approx(923.0)
        assert "buffer_depth" in health_msgs[0]
    finally:
        await sim.stop()
        buf.close()


async def test_gateway_sd_watcher_and_local_upload_endpoint(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    buf = OfflineBuffer(settings.buffer_db_path)
    mqtt = FakeMqttTransport(connected=True)
    sim = SimulatedMeshTransport(FLEET_SECRET, node_count=1, auto_generate=False)
    svc = GatewayService(settings, sim, mqtt, buf)

    # Mock backend HTTP transport receiving bulk image uploads
    received_uploads: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        received_uploads.append(str(request.url))
        return httpx.Response(201, json={"uploaded": 1})

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    watcher = RemovableMediaWatcher(
        watch_dir=settings.media_watch_dir,
        staging_dir=settings.media_staging_dir,
        buffer=buf,
        backend_api_url="https://backend.local",
        gateway_api_token="gw-tok",
        http_client=mock_http,
    )

    try:
        # Place valid JPEG on mounted SD folder CAM-001/
        sd_node_dir = settings.media_watch_dir / "CAM-001"
        sd_node_dir.mkdir(parents=True, exist_ok=True)
        fake_jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\xff\xd9"
        (sd_node_dir / "IMG_0001.jpg").write_bytes(fake_jpeg)

        queued = watcher.scan_once()
        assert len(queued) == 1
        assert buf.image_depth() == 1
        flushed = await watcher.flush_pending_uploads()
        assert flushed == 1
        assert buf.image_depth() == 0
        assert len(received_uploads) == 1

        # Also test local HTTP station endpoint (FR-GW-03)
        app = create_gateway_local_app(svc, watcher, settings.local_api_token)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gateway"
        ) as local_client:
            resp = await local_client.post(
                "/local/ingest/images",
                headers={"Authorization": "Bearer station-secret-token"},
                data={"default_node_id": "CAM-001"},
                files=[("files", ("usb_photo.jpg", fake_jpeg, "image/jpeg"))],
            )
        assert resp.status_code == 200
        assert resp.json()["staged_count"] == 1
        assert resp.json()["flushed_count"] == 1
    finally:
        await mock_http.aclose()
        buf.close()


async def test_http_backend_transport_ingests_live_frames(tmp_path: Path) -> None:
    be_cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'be.db'}",
        local_storage_dir=str(tmp_path / "buckets"),
        jwt_secret="http-bridge-test-secret-key-at-least-32-bytes!",
        cookie_secure=False,
        bootstrap_admin_email="admin@dwc.lk",
        bootstrap_admin_password="SuperAdmin!2026",
        gateway_ingest_token="gw-bridge-token",
    )
    be_app = create_app(be_cfg)
    gw_settings = _make_settings(tmp_path)
    buf = OfflineBuffer(gw_settings.buffer_db_path)
    sim = SimulatedMeshTransport(FLEET_SECRET, node_count=1, auto_generate=False)

    async with be_app.router.lifespan_context(be_app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=be_app), base_url="http://backend"
        ) as http_client:
            http_bridge = HttpBackendTransport(
                backend_api_url="http://backend",
                gateway_api_token="gw-bridge-token",
                http_client=http_client,
            )
            svc = GatewayService(gw_settings, sim, http_bridge, buf)
            try:
                pkt = encode_detection(
                    DetectionPacket(
                        nid="CAM-001",
                        rtc=1_794_320_500,
                        label="elephas_maximus",
                        conf=0.95,
                        batt=88,
                        lat=7.25,
                        lng=80.59,
                        seq=1,
                        hops=1,
                    ),
                    FLEET_SECRET,
                )
                res = await svc.process_radio_frame(
                    RadioFrame(pkt, -80.0, 7.0, 9, 923.0)
                )
                assert res == "accepted"
                assert buf.uplink_depth() == 0

                tok = (
                    await http_client.post(
                        "/api/v1/auth/token",
                        data={"username": "admin@dwc.lk", "password": "SuperAdmin!2026"},
                    )
                ).json()["access_token"]
                nodes = (
                    await http_client.get(
                        "/api/v1/nodes", headers={"Authorization": f"Bearer {tok}"}
                    )
                ).json()
                assert len(nodes) == 1
                assert nodes[0]["node_id"] == "CAM-001"
                assert nodes[0]["latest_detection"]["label"] == "elephas_maximus"
            finally:
                buf.close()
