"""Integration and 100-node load tests for ingestion, alerts, SSE, planner, analytics, and commands."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time

import httpx
import pytest
from sqlalchemy import func, select

from neth_backend.config import BackendSettings
from neth_backend.db.models import Alert, AuditLog, Detection, QuarantinedMessage, Telemetry
from neth_backend.main import create_app
from neth_backend.services.ingestion import ingest_mqtt_message, sweep_stale_nodes_and_gateways


pytestmark = pytest.mark.integration


def _make_cfg(tmp_path: Path, name: str = "ing.db") -> BackendSettings:
    return BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / name}",
        jwt_secret="ingestion-integration-secret-key-32bytes!",
        cookie_secure=False,
        bootstrap_admin_email="admin@dwc.lk",
        bootstrap_admin_password="SuperAdmin!2026",
        gateway_ingest_token="gw-ingest-secret",
    )


async def test_full_ingestion_alerts_analytics_planner_commands_and_sse(tmp_path: Path) -> None:
    published_downlinks: list[tuple[str, dict]] = []

    async def fake_publisher(topic: str, payload: dict) -> bool:
        published_downlinks.append((topic, payload))
        return True

    app = create_app(_make_cfg(tmp_path), downlink_publisher=fake_publisher)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            login = await client.post(
                "/api/v1/auth/token",
                data={"username": "admin@dwc.lk", "password": "SuperAdmin!2026"},
            )
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # Create a Ranger to verify Ranger workflows
            await client.post(
                "/api/v1/users",
                headers=headers,
                json={
                    "email": "ranger@dwc.lk",
                    "name": "Field Ranger",
                    "password": "RangerField!2026",
                    "role": "RANGER",
                },
            )
            r_login = await client.post(
                "/api/v1/auth/token",
                data={"username": "ranger@dwc.lk", "password": "RangerField!2026"},
            )
            r_headers = {"Authorization": f"Bearer {r_login.json()['access_token']}"}

            now = datetime.now(timezone.utc)
            async with app.state.session_factory() as db:
                # Gateway health with non-zero offline buffer (FR-BUF-03)
                await ingest_mqtt_message(
                    db,
                    "neth/v1/gateway/GW-01/health",
                    {
                        "gateway_id": "GW-01",
                        "ts": now.isoformat(),
                        "buffer_depth": 3,
                        "rssi_dbm": -82.5,
                        "snr_db": 8.0,
                        "spreading_factor": 9,
                        "band_mhz": 923.0,
                    },
                    app.state.settings,
                    hub=app.state.realtime_hub,
                )
                # Two heartbeats for CAM-01 showing storage growth + low battery alert
                await ingest_mqtt_message(
                    db,
                    "neth/v1/uplink/GW-01",
                    {
                        "nid": "CAM-01",
                        "type": "TELEMETRY_HEARTBEAT",
                        "rtc": (now - timedelta(hours=1)).timestamp(),
                        "gateway_received_at": (now - timedelta(hours=1)).isoformat(),
                        "batt": 28,
                        "lat": 7.251,
                        "lng": 80.591,
                        "sto": 70,
                        "pcnt": 4,
                        "bme280": {"temp_c": 26.2},
                    },
                    app.state.settings,
                    hub=app.state.realtime_hub,
                )
                await ingest_mqtt_message(
                    db,
                    "neth/v1/uplink/GW-01",
                    {
                        "nid": "CAM-01",
                        "type": "TELEMETRY_HEARTBEAT",
                        "rtc": now.timestamp(),
                        "gateway_received_at": now.isoformat(),
                        "batt": 19,
                        "lat": 7.251,
                        "lng": 80.591,
                        "sto": 90,
                        "pcnt": 12,
                        "bme280": {"temp_c": 27.0, "humidity_pct": 79.0},
                    },
                    app.state.settings,
                    hub=app.state.realtime_hub,
                )

            # Verify node enrichment, gateway buffer depth, alerts deduplication, analytics & planner
            nodes = (await client.get("/api/v1/nodes", headers=r_headers)).json()
            assert len(nodes) == 1
            assert nodes[0]["battery_pct"] == 19.0
            assert nodes[0]["latest_climate"]["temp_c"] == 27.0

            gws = (await client.get("/api/v1/gateways/status", headers=r_headers)).json()
            assert gws[0]["buffer_depth"] == 3
            assert gws[0]["spreading_factor"] == 9

            alerts = (await client.get("/api/v1/alerts?acknowledged=false", headers=r_headers)).json()
            alert_types = {a["type"] for a in alerts}
            assert {"LOW_BATTERY", "STORAGE_NEAR_FULL"} <= alert_types

            # Acknowledge first alert as Ranger + verify AuditLog
            ack_resp = await client.post(
                f"/api/v1/alerts/{alerts[0]['id']}/acknowledge", headers=r_headers
            )
            assert ack_resp.status_code == 200
            assert ack_resp.json()["ack_by"]

            # Test <1s real-time SSE detection delivery (FR-MAP-04)
            ticket = (await client.post("/api/v1/auth/stream-ticket", headers=r_headers)).json()[
                "ticket"
            ]
            received_sse: list[str] = []

            async def _read_sse() -> None:
                async with client.stream(
                    "GET", f"/api/v1/stream/events?ticket={ticket}&max_events=1"
                ) as resp:
                    assert resp.status_code == 200
                    async for line in resp.aiter_lines():
                        if line.startswith("data:") and "elephas_maximus" in line:
                            received_sse.append(line)
                            break

            sse_task = asyncio.create_task(_read_sse())
            await asyncio.sleep(0.05)
            t_start = time.monotonic()
            async with app.state.session_factory() as db:
                await ingest_mqtt_message(
                    db,
                    "neth/v1/uplink/GW-01",
                    {
                        "nid": "CAM-01",
                        "type": "DETECTION_EVENT",
                        "rtc": now.timestamp(),
                        "gateway_received_at": now.isoformat(),
                        "label": "elephas_maximus",
                        "conf": 0.93,
                        "hops": 1,
                    },
                    app.state.settings,
                    hub=app.state.realtime_hub,
                )
            await asyncio.wait_for(sse_task, timeout=1.0)
            elapsed = time.monotonic() - t_start
            assert elapsed < 1.0  # FR-MAP-04
            assert len(received_sse) == 1

            # Analytics endpoint
            trends = (
                await client.get("/api/v1/analytics/trends?node_ids=CAM-01", headers=r_headers)
            ).json()
            assert trends["nodes"][0]["node_id"] == "CAM-01"
            assert len(trends["nodes"][0]["points"]) == 2
            assert trends["species_frequency"][0]["label"] == "elephas_maximus"

            # Retrieval planner ranking and reset
            plan = (await client.get("/api/v1/planner/retrievals", headers=r_headers)).json()
            assert plan[0]["node_id"] == "CAM-01"
            assert plan[0]["priority_score"] > 60.0
            done = (
                await client.post(
                    "/api/v1/planner/retrievals/CAM-01/complete",
                    headers=r_headers,
                    json={"notes": "Swapped 32GB SD"},
                )
            ).json()
            assert done["node"]["priority_score"] == 0.0

            # Downlink command dispatch -> CMD_ACK updates status & hops
            cmd_resp = await client.post(
                "/api/v1/commands",
                headers=r_headers,
                json={
                    "node_id": "CAM-01",
                    "type": "SET_HEARTBEAT",
                    "params": {"interval_sec": 600},
                },
            )
            assert cmd_resp.status_code == 201
            cmd_data = cmd_resp.json()
            assert cmd_data["status"] == "pending"
            assert len(published_downlinks) == 1

            async with app.state.session_factory() as db:
                await ingest_mqtt_message(
                    db,
                    "neth/v1/command_ack/GW-01",
                    {
                        "nid": "CAM-01",
                        "cmd_seq": cmd_data["cmd_seq"],
                        "status": "applied",
                        "hops": 2,
                    },
                    app.state.settings,
                    hub=app.state.realtime_hub,
                )

            cmds = (await client.get("/api/v1/commands?node_id=CAM-01", headers=r_headers)).json()
            assert cmds[0]["status"] == "applied"
            assert cmds[0]["hops"] == 2

            # Stale sweep marks node offline after 3 * cadence (3 * 600 = 1800s) & flags silent gateway
            async with app.state.session_factory() as db:
                sweep = await sweep_stale_nodes_and_gateways(
                    db,
                    app.state.settings,
                    hub=app.state.realtime_hub,
                    now_override=now + timedelta(seconds=1805),
                )
                assert sweep["nodes_marked_offline"] == 1
                assert sweep["gateway_alerts"] == 1


async def test_100_node_ingestion_throughput_no_packet_loss(tmp_path: Path) -> None:
    """Verify FR-ING-04 and NFR-PERF-02: 100 nodes sustained without loss."""
    app = create_app(_make_cfg(tmp_path, "load100.db"))
    async with app.router.lifespan_context(app):
        now_ts = datetime.now(timezone.utc).timestamp()

        async def _send_node_burst(idx: int) -> None:
            nid = f"N-{idx:03d}"
            async with app.state.session_factory() as db:
                r1 = await ingest_mqtt_message(
                    db,
                    "neth/v1/uplink/GW-01",
                    {
                        "nid": nid,
                        "type": "TELEMETRY_HEARTBEAT",
                        "rtc": now_ts,
                        "batt": 80 - (idx % 30),
                        "lat": 7.0 + idx * 0.001,
                        "lng": 80.5 + idx * 0.001,
                        "sto": idx % 95,
                        "pcnt": 2,
                    },
                    app.state.settings,
                    hub=app.state.realtime_hub,
                )
                assert r1["status"] == "ingested"
                r2 = await ingest_mqtt_message(
                    db,
                    "neth/v1/uplink/GW-01",
                    {
                        "nid": nid,
                        "type": "DETECTION_EVENT",
                        "rtc": now_ts + 1,
                        "label": "axis_axis",
                        "conf": 0.89,
                    },
                    app.state.settings,
                    hub=app.state.realtime_hub,
                )
                assert r2["status"] == "ingested"

        # Process 100 nodes in bounded batches of 20 concurrent tasks
        for start in range(0, 100, 20):
            await asyncio.gather(*(_send_node_burst(i) for i in range(start, start + 20)))

        async with app.state.session_factory() as db:
            tel_count = int((await db.execute(select(func.count()).select_from(Telemetry))).scalar_one())
            det_count = int((await db.execute(select(func.count()).select_from(Detection))).scalar_one())
            assert tel_count == 100
            assert det_count == 100
