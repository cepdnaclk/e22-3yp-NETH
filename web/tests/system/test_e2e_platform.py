"""End-to-end cross-service system tests: Node -> Gateway -> Buffer/MQTT -> Backend -> Storage."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
import io
import json
from pathlib import Path

import httpx
from PIL import Image as PILImage
import pytest
from sqlalchemy import func, select

from neth_backend.config import BackendSettings
from neth_backend.db.models import Telemetry
from neth_backend.main import create_app
from neth_backend.services.ingestion import ingest_mqtt_message
from neth_gateway.buffer import OfflineBuffer
from neth_gateway.config import GatewaySettings
from neth_gateway.hal import RadioFrame, SimulatedMeshTransport
from neth_gateway.media_ingest import RemovableMediaWatcher
from neth_gateway.service import GatewayService
from neth_proto import (
    ClimateReading,
    DetectionPacket,
    HeartbeatPacket,
    encode_detection,
    encode_heartbeat,
)
from tests.conftest import FLEET_SECRET


pytestmark = pytest.mark.system


class InProcessMqttBus:
    """In-memory bidirectional MQTT bus wiring GatewayService <-> Backend ingestion."""

    def __init__(self, app) -> None:
        self._app = app
        self._connected = True
        self._gw_handler: Callable[[str, bytes], Awaitable[None]] | None = None

    @property
    def is_connected(self) -> bool:
        return self._connected

    def set_online(self, online: bool) -> None:
        self._connected = online

    async def connect(self) -> None:
        pass

    async def disconnect(self) -> None:
        self._connected = False

    def set_message_handler(self, handler: Callable[[str, bytes], Awaitable[None]]) -> None:
        self._gw_handler = handler

    async def publish(self, topic: str, payload: bytes, qos: int = 1) -> bool:
        if not self._connected:
            return False
        async with self._app.state.session_factory() as db:
            await ingest_mqtt_message(
                db,
                topic,
                payload,
                self._app.state.settings,
                hub=self._app.state.realtime_hub,
            )
        return True

    async def deliver_downlink_to_gateway(self, topic: str, payload: dict) -> bool:
        if not self._connected or self._gw_handler is None:
            return False
        await self._gw_handler(topic, json.dumps(payload).encode("utf-8"))
        return True


async def test_e2e_path_a_outage_replay_path_b_retrieval_and_downlink(tmp_path: Path) -> None:
    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'e2e.db'}",
        local_storage_dir=str(tmp_path / "buckets"),
        jwt_secret="e2e-system-test-jwt-secret-key-32-bytes!",
        cookie_secure=False,
        bootstrap_admin_email="admin@dwc.lk",
        bootstrap_admin_password="SuperAdmin!2026",
        gateway_ingest_token="gw-machine-token-1234",
    )

    bus_holder: dict[str, InProcessMqttBus] = {}

    async def downlink_pub(topic: str, payload: dict) -> bool:
        return await bus_holder["bus"].deliver_downlink_to_gateway(topic, payload)

    app = create_app(cfg, downlink_publisher=downlink_pub)
    bus = InProcessMqttBus(app)
    bus_holder["bus"] = bus

    gw_settings = GatewaySettings(
        gateway_id="GW-01",
        fleet_secret=FLEET_SECRET.decode("utf-8"),
        buffer_db_path=tmp_path / "gw_buf.db",
        media_watch_dir=tmp_path / "sd_card",
        media_staging_dir=tmp_path / "staging",
        backend_api_url="http://test",
        gateway_api_token="gw-machine-token-1234",
        local_api_token="station-tok",
    )
    gw_buf = OfflineBuffer(gw_settings.buffer_db_path)
    sim = SimulatedMeshTransport(FLEET_SECRET, node_count=2, auto_generate=False)
    gw_svc = GatewayService(gw_settings, sim, bus, gw_buf)

    async with app.router.lifespan_context(app):
        await sim.start()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            watcher = RemovableMediaWatcher(
                watch_dir=gw_settings.media_watch_dir,
                staging_dir=gw_settings.media_staging_dir,
                buffer=gw_buf,
                backend_api_url="http://test",
                gateway_api_token="gw-machine-token-1234",
                http_client=client,
            )

            try:
                tok = (
                    await client.post(
                        "/api/v1/auth/token",
                        data={"username": "admin@dwc.lk", "password": "SuperAdmin!2026"},
                    )
                ).json()["access_token"]
                hdr = {"Authorization": f"Bearer {tok}"}

                # --- Scenario A: Live Path A + <1s SSE delivery ---
                ticket = (
                    await client.post("/api/v1/auth/stream-ticket", headers=hdr)
                ).json()["ticket"]
                sse_lines: list[str] = []

                async def _watch_sse() -> None:
                    async with client.stream(
                        "GET", f"/api/v1/stream/events?ticket={ticket}&max_events=5"
                    ) as resp:
                        async for line in resp.aiter_lines():
                            if line.startswith("data:") and "elephas_maximus" in line:
                                sse_lines.append(line)
                                break

                sse_task = asyncio.create_task(_watch_sse())
                await asyncio.sleep(0.05)

                t_cap = datetime(2026, 11, 29, 10, 0, 0, tzinfo=timezone.utc)
                hb_raw = encode_heartbeat(
                    HeartbeatPacket(
                        nid="CAM-001",
                        rtc=int(t_cap.timestamp()),
                        batt=81,
                        lat=7.255,
                        lng=80.595,
                        sto=92,
                        pcnt=8,
                        bme280=ClimateReading(temp_c=27.5, humidity_pct=None, pressure_hpa=1010.2),
                        seq=1,
                        hops=2,
                    ),
                    FLEET_SECRET,
                )
                det_raw = encode_detection(
                    DetectionPacket(
                        nid="CAM-001",
                        rtc=int(t_cap.timestamp()) + 5,
                        label="elephas_maximus",
                        conf=0.94,
                        seq=2,
                        hops=2,
                    ),
                    FLEET_SECRET,
                )
                assert await gw_svc.process_radio_frame(RadioFrame(hb_raw, -88.0, 6.0, 9, 923.0)) == "accepted"
                assert await gw_svc.process_radio_frame(RadioFrame(det_raw, -87.0, 6.5, 9, 923.0)) == "accepted"
                await asyncio.wait_for(sse_task, timeout=1.0)
                assert len(sse_lines) == 1

                # --- Scenario B: Outage Buffering & Zero-Loss Replay ---
                bus.set_online(False)
                for seq in range(3, 13):
                    pkt = encode_heartbeat(
                        HeartbeatPacket(
                            nid="CAM-002",
                            rtc=int(t_cap.timestamp()) + seq * 60,
                            batt=75,
                            lat=7.260,
                            lng=80.600,
                            sto=30 + seq,
                            pcnt=seq,
                            seq=seq,
                            hops=1,
                        ),
                        FLEET_SECRET,
                    )
                    await gw_svc.process_radio_frame(RadioFrame(pkt, -82.0, 7.0, 9, 923.0))

                assert gw_buf.uplink_depth() == 10
                bus.set_online(True)
                replayed = await gw_svc.flush_offline_buffer()
                assert replayed == 10
                assert gw_buf.uplink_depth() == 0

                async with app.state.session_factory() as db:
                    tel_count = int(
                        (await db.execute(select(func.count()).select_from(Telemetry))).scalar_one()
                    )
                    assert tel_count == 11  # 1 from CAM-001 + 10 replayed from CAM-002

                # --- Scenario C: Path B Retrieval Planner + SD Watcher + Context Join ---
                plan = (await client.get("/api/v1/planner/retrievals", headers=hdr)).json()
                assert plan[0]["node_id"] == "CAM-001"

                sd_dir = gw_settings.media_watch_dir / "CAM-001"
                sd_dir.mkdir(parents=True, exist_ok=True)
                img = PILImage.new("RGB", (640, 480), color=(30, 140, 50))
                exif = PILImage.Exif()
                exif[36867] = "2026:11:29 10:00:08"
                exif[270] = "CAM-001"
                buf_io = io.BytesIO()
                img.save(buf_io, format="JPEG", exif=exif.tobytes())
                (sd_dir / "CAPTURE_0001.jpg").write_bytes(buf_io.getvalue())

                assert len(watcher.scan_once()) == 1
                assert await watcher.flush_pending_uploads() == 1

                gal = (await client.get("/api/v1/images?node_id=CAM-001", headers=hdr)).json()
                assert gal["total"] == 1
                img_item = gal["items"][0]
                assert img_item["context"]["temp_c"] == 27.5
                assert img_item["classification"]["edge_label"] == "elephas_maximus"

                await client.patch(
                    f"/api/v1/images/{img_item['id']}/classification",
                    headers=hdr,
                    json={"label": "elephas_maximus_juv", "reason": "Confirmed juvenile"},
                )
                done = (
                    await client.post(
                        "/api/v1/planner/retrievals/CAM-001/complete",
                        headers=hdr,
                        json={"notes": "SD card swapped"},
                    )
                ).json()
                assert done["node"]["priority_score"] == 0.0

                # --- Scenario D: Downlink Command Loop ---
                cmd_resp = (
                    await client.post(
                        "/api/v1/commands",
                        headers=hdr,
                        json={
                            "node_id": "CAM-002",
                            "type": "SET_HEARTBEAT",
                            "params": {"interval_sec": 300},
                        },
                    )
                ).json()
                assert cmd_resp["status"] == "pending"

                async for ack_frame in sim.receive():
                    await gw_svc.process_radio_frame(ack_frame)
                    break

                cmds = (await client.get("/api/v1/commands?node_id=CAM-002", headers=hdr)).json()
                assert cmds[0]["status"] == "applied"
                assert cmds[0]["hops"] == 2
                assert sim.nodes["CAM-002"].heartbeat_sec == 300
            finally:
                await sim.stop()
                gw_buf.close()
