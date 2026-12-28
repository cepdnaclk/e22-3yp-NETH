"""Adversarial security tests for gateway quarantine, auth, and SD traversal."""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest

from neth_gateway.buffer import OfflineBuffer
from neth_gateway.config import GatewaySettings
from neth_gateway.hal import RadioFrame, SimulatedMeshTransport
from neth_gateway.media_ingest import RemovableMediaWatcher, create_gateway_local_app
from neth_gateway.service import GatewayService
from tests.conftest import FLEET_SECRET
from tests.integration.test_gateway_service import FakeMqttTransport


pytestmark = pytest.mark.security


async def test_corrupt_lora_frames_quarantined_never_dropped(tmp_path: Path) -> None:
    settings = GatewaySettings(
        gateway_id="GW-SEC",
        fleet_secret=FLEET_SECRET.decode("utf-8"),
        buffer_db_path=tmp_path / "gw.db",
        media_watch_dir=tmp_path / "watch",
        media_staging_dir=tmp_path / "stage",
        local_api_token="tok-1234",
    )
    buf = OfflineBuffer(settings.buffer_db_path)
    mqtt = FakeMqttTransport(connected=True)
    sim = SimulatedMeshTransport(FLEET_SECRET, node_count=1, auto_generate=False)
    svc = GatewayService(settings, sim, mqtt, buf)

    try:
        res = await svc.process_radio_frame(
            RadioFrame(
                raw=b"\x4e\xff\xff\x00MALFORMED_GARBAGE",
                rssi_dbm=-110.0,
                snr_db=-5.0,
                spreading_factor=12,
                band_mhz=923.0,
            )
        )
        assert res == "quarantined"
        assert svc.get_health_snapshot()["rx_quarantine_count"] == 1
        quarantine_msgs = [
            msg for topic, msg in mqtt.published if topic == "neth/v1/quarantine/GW-SEC"
        ]
        assert len(quarantine_msgs) == 1
        assert "error_reason" in quarantine_msgs[0]
        assert "raw_b64" in quarantine_msgs[0]
    finally:
        buf.close()


def test_sd_watcher_rejects_non_images_and_symlinks(tmp_path: Path) -> None:
    watch = tmp_path / "sd_watch"
    stage = tmp_path / "staging"
    outside = tmp_path / "secret.jpg"
    watch.mkdir()
    outside.write_bytes(b"\xff\xd8\xff\xe0SECRET")
    # Spoofed executable disguised with .jpg extension
    (watch / "malware.jpg").write_bytes(b"MZ\x90\x00THIS_IS_NOT_JPEG")

    # Attempt symlink escape if OS permits symlink creation
    symlink_path = watch / "escape.jpg"
    symlink_created = False
    try:
        os.symlink(outside, symlink_path)
        symlink_created = True
    except (OSError, NotImplementedError):
        pass

    buf = OfflineBuffer(tmp_path / "buf.db")
    watcher = RemovableMediaWatcher(watch, stage, buf, "https://backend")
    try:
        queued = watcher.scan_once()
        assert queued == []
        assert str(watch / "malware.jpg") in watcher.rejected_paths
        if symlink_created:
            assert str(symlink_path) in watcher.rejected_paths
    finally:
        buf.close()


async def test_gateway_local_station_rejects_unauthenticated_and_bad_uploads(tmp_path: Path) -> None:
    settings = GatewaySettings(
        gateway_id="GW-01",
        fleet_secret=FLEET_SECRET.decode("utf-8"),
        buffer_db_path=tmp_path / "gw.db",
        media_watch_dir=tmp_path / "watch",
        media_staging_dir=tmp_path / "stage",
        local_api_token="strong-station-token",
    )
    buf = OfflineBuffer(settings.buffer_db_path)
    mqtt = FakeMqttTransport(connected=True)
    sim = SimulatedMeshTransport(FLEET_SECRET, node_count=1, auto_generate=False)
    svc = GatewayService(settings, sim, mqtt, buf)
    watcher = RemovableMediaWatcher(
        settings.media_watch_dir, settings.media_staging_dir, buf, "https://backend"
    )
    app = create_gateway_local_app(svc, watcher, settings.local_api_token)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gateway"
        ) as client:
            unauth = await client.get("/local/buffer")
            assert unauth.status_code == 401

            wrong = await client.get(
                "/local/buffer", headers={"Authorization": "Bearer wrong"}
            )
            assert wrong.status_code == 403

            bad_file = await client.post(
                "/local/ingest/images",
                headers={"Authorization": "Bearer strong-station-token"},
                files=[("files", ("../../evil.jpg", b"#!/bin/sh\nrm -rf /", "image/jpeg"))],
            )
            assert bad_file.status_code == 200
            assert bad_file.json()["staged_count"] == 0
            assert bad_file.json()["rejected_files"] == ["evil.jpg"]
    finally:
        buf.close()
