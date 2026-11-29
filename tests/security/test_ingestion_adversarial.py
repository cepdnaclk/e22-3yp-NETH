"""Adversarial tests for ingestion quarantine, LIKE wildcard escaping, and stream auth."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from neth_backend.config import BackendSettings
from neth_backend.db.models import QuarantinedMessage
from neth_backend.main import create_app
from neth_backend.services.ingestion import ingest_mqtt_message


pytestmark = pytest.mark.security


async def test_malformed_and_tampered_messages_are_quarantined_never_dropped(tmp_path: Path) -> None:
    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'quarantine.db'}",
        jwt_secret="quarantine-sec-secret-key-at-least-32-bytes!",
        cookie_secure=False,
    )
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with app.state.session_factory() as db:
            bad_inputs = [
                ("neth/v1/uplink/GW-01", b"\xff\xfe\xfd"),  # invalid UTF-8
                ("neth/v1/uplink/GW-01", "{not json"),  # malformed JSON
                ("neth/v1/uplink/GW-01", "[1,2,3]"),  # non-dict JSON
                (
                    "neth/v1/uplink/GW-01",
                    {
                        "nid": "../../etc",
                        "type": "TELEMETRY_HEARTBEAT",
                        "rtc": 1700000000,
                        "batt": 50,
                        "lat": 7.0,
                        "lng": 80.0,
                        "sto": 10,
                        "pcnt": 1,
                    },
                ),  # invalid node ID
                (
                    "neth/v1/uplink/GW-01",
                    {
                        "nid": "CAM-1",
                        "type": "TELEMETRY_HEARTBEAT",
                        "rtc": 1700000000,
                        "batt": 50,
                        "lat": 99.9,  # invalid lat
                        "lng": 80.0,
                        "sto": 10,
                        "pcnt": 1,
                    },
                ),
                (
                    "neth/v1/quarantine/GW-01",
                    {"gateway_id": "GW-01", "error_reason": "Invalid MIC signature", "raw_b64": "AAAA"},
                ),
            ]
            for topic, payload in bad_inputs:
                res = await ingest_mqtt_message(db, topic, payload, cfg)
                assert res["status"] == "quarantined"

            rows = list((await db.execute(select(QuarantinedMessage))).scalars().all())
            assert len(rows) == len(bad_inputs)


async def test_detections_like_wildcard_escape_and_stream_ticket_enforcement(tmp_path: Path) -> None:
    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'sec_stream.db'}",
        jwt_secret="sec-stream-secret-key-at-least-32-bytes-long!",
        cookie_secure=False,
        bootstrap_admin_email="admin@dwc.lk",
        bootstrap_admin_password="SuperAdmin!2026",
    )
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with app.state.session_factory() as db:
            now = datetime.now(timezone.utc).timestamp()
            await ingest_mqtt_message(
                db,
                "neth/v1/uplink/GW-01",
                {
                    "nid": "CAM-1",
                    "type": "DETECTION_EVENT",
                    "rtc": now,
                    "label": "panthera_pardus",
                    "conf": 0.91,
                },
                cfg,
            )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            login = await client.post(
                "/api/v1/auth/token",
                data={"username": "admin@dwc.lk", "password": "SuperAdmin!2026"},
            )
            access = login.json()["access_token"]
            hdr = {"Authorization": f"Bearer {access}"}

            # Passing SQL LIKE wildcard "%" must NOT dump all detections
            wildcard = await client.get("/api/v1/detections?species=%", headers=hdr)
            assert wildcard.status_code == 200
            assert wildcard.json() == []

            # Normal bearer JWT cannot be passed as stream ticket
            bad_stream = await client.get(f"/api/v1/stream/events?ticket={access}")
            assert bad_stream.status_code == 401
