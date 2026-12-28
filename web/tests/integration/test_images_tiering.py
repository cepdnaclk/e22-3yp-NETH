"""Integration tests for bulk image ingestion, context join, tiering, eviction, and archive."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
from pathlib import Path

import httpx
from PIL import Image as PILImage
import pytest
from sqlalchemy import update

from neth_backend.config import BackendSettings
from neth_backend.db.models import Image
from neth_backend.main import create_app
from neth_backend.services.ingestion import ingest_mqtt_message


pytestmark = pytest.mark.integration


def _make_jpeg(
    color: tuple[int, int, int] = (40, 120, 60),
    exif_dt: str | None = None,
    exif_desc: str | None = None,
) -> bytes:
    img = PILImage.new("RGB", (640, 480), color=color)
    buf = io.BytesIO()
    exif = PILImage.Exif()
    if exif_dt:
        exif[36867] = exif_dt
    if exif_desc:
        exif[270] = exif_desc
    img.save(buf, format="JPEG", exif=exif.tobytes() if (exif_dt or exif_desc) else b"")
    return buf.getvalue()


async def test_bulk_upload_dedupe_context_join_eviction_and_archive(tmp_path: Path) -> None:
    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'storage.db'}",
        local_storage_dir=str(tmp_path / "buckets"),
        jwt_secret="storage-integration-secret-key-at-least-32!",
        cookie_secure=False,
        bootstrap_admin_email="admin@dwc.lk",
        bootstrap_admin_password="SuperAdmin!2026",
        warm_cache_max_mb=1,
        warm_cache_ttl_days=30,
        archive_after_days=60,
    )
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        t_capture = datetime(2026, 11, 20, 9, 30, 0, tzinfo=timezone.utc)
        async with app.state.session_factory() as db:
            await ingest_mqtt_message(
                db,
                "neth/v1/uplink/GW-01",
                {
                    "nid": "CAM-01",
                    "type": "TELEMETRY_HEARTBEAT",
                    "rtc": t_capture.timestamp(),
                    "batt": 77,
                    "lat": 7.255,
                    "lng": 80.595,
                    "sto": 44,
                    "pcnt": 3,
                    "bme280": {"temp_c": 28.4, "humidity_pct": 74.0, "pressure_hpa": 1009.5},
                },
                cfg,
            )
            await ingest_mqtt_message(
                db,
                "neth/v1/uplink/GW-01",
                {
                    "nid": "CAM-01",
                    "type": "DETECTION_EVENT",
                    "rtc": (t_capture + timedelta(seconds=15)).timestamp(),
                    "label": "panthera_pardus",
                    "conf": 0.92,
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
            hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # 1. Image with EXIF DateTimeOriginal + node ID -> auto-joined to telemetry & detection
            jpg1 = _make_jpeg(
                color=(10, 100, 30),
                exif_dt="2026:11:20 09:30:10",
                exif_desc="NID=CAM-01",
            )
            # 2. Image lacking EXIF -> needs_confirmation first, then succeeds with ranger confirmation
            jpg2 = _make_jpeg(color=(150, 90, 20))

            up1 = await client.post(
                "/api/v1/images/bulk",
                headers=hdr,
                files=[
                    ("files", ("IMG_001.jpg", jpg1, "image/jpeg")),
                    ("files", ("UNKNOWN.jpg", jpg2, "image/jpeg")),
                ],
            )
            assert up1.status_code == 201
            body1 = up1.json()
            assert body1["ingested"] == 1
            assert body1["needs_confirmation"] == 1
            img1_id = body1["results"][0]["image_id"]
            assert body1["results"][0]["label"] == "panthera_pardus"

            # Re-upload duplicate jpg1 + confirmed jpg2
            up2 = await client.post(
                "/api/v1/images/bulk",
                headers=hdr,
                data={
                    "default_node_id": "CAM-01",
                    "captured_at_overrides": '{"UNKNOWN.jpg":"2026-11-20T12:00:00Z"}',
                },
                files=[
                    ("files", ("IMG_001.jpg", jpg1, "image/jpeg")),
                    ("files", ("UNKNOWN.jpg", jpg2, "image/jpeg")),
                ],
            )
            assert up2.status_code == 201
            assert up2.json()["duplicates"] == 1
            assert up2.json()["ingested"] == 1
            img2_id = up2.json()["results"][1]["image_id"]

            # Verify gallery filtering, context, and lazy thumbnail/original retrieval
            gal = (
                await client.get(
                    "/api/v1/images?node_id=CAM-01&species=pardus&lat=7.255&lng=80.595&radius_km=5",
                    headers=hdr,
                )
            ).json()
            assert gal["total"] == 1
            item = gal["items"][0]
            assert item["context"]["temp_c"] == 28.4
            assert item["context"]["battery_pct"] == 77.0
            assert item["classification"]["edge_label"] == "panthera_pardus"

            thumb = await client.get(item["thumbnail_url"], headers=hdr)
            assert thumb.status_code == 200
            assert thumb.headers["content-type"] == "image/webp"

            # Human label correction preserves edge_label & records history (FR-IMG-07)
            corr = await client.patch(
                f"/api/v1/images/{img1_id}/classification",
                headers=hdr,
                json={"label": "prionailurus_viverrinus", "reason": "Fishing cat stripes visible"},
            )
            assert corr.status_code == 200
            assert corr.json()["label"] == "prionailurus_viverrinus"
            assert corr.json()["edge_label"] == "panthera_pardus"
            assert corr.json()["source"] == "human"
            assert len(corr.json()["history"]) == 1

            # Star img1 AND star category "unclassified" -> neither should be evicted on age sweep
            assert (
                await client.post(
                    f"/api/v1/images/{img1_id}/star", headers=hdr, json={"starred": True}
                )
            ).status_code == 200

            # Upload third image (unstarred, different species) and backdate img2 & img3 for eviction
            jpg3 = _make_jpeg(color=(200, 200, 10))
            up3 = await client.post(
                "/api/v1/images/bulk",
                headers=hdr,
                data={
                    "default_node_id": "CAM-01",
                    "captured_at_overrides": '{"OLD.jpg":"2026-08-01T09:30:00Z"}',
                },
                files=[("files", ("OLD.jpg", jpg3, "image/jpeg"))],
            )
            img3_id = up3.json()["results"][0]["image_id"]

            # Star "unclassified" category so img2 stays warm while img3 (we give it another label) evicts
            await client.patch(
                f"/api/v1/images/{img3_id}/classification",
                headers=hdr,
                json={"label": "sus_scrofa", "reason": "Wild boar"},
            )
            await client.post(
                "/api/v1/images/starred-categories",
                headers=hdr,
                json={"label": "unclassified"},
            )

            old_dt = datetime.now(timezone.utc) - timedelta(days=100)
            async with app.state.session_factory() as db:
                await db.execute(
                    update(Image).values(last_accessed_at=old_dt, captured_at=old_dt)
                )
                await db.commit()

            evict_res = (await client.post("/api/v1/admin/storage/evict", headers=hdr)).json()
            # Only img3 should be evicted; img1 (starred) and img2 (starred category) stay warm!
            assert evict_res["evicted_age"] == 1

            # Archive cold bucket image (img3) -> moved to archive bucket, lazy read still works!
            arch_res = (
                await client.post(
                    "/api/v1/admin/storage/archive",
                    headers=hdr,
                    json={"older_than_days": 60},
                )
            ).json()
            assert arch_res["archived_count"] == 1

            orig_archived = await client.get(f"/api/v1/images/{img3_id}/original", headers=hdr)
            assert orig_archived.status_code == 200
            assert orig_archived.content == jpg3

            # Admin health & config endpoints
            health = (await client.get("/api/v1/admin/health", headers=hdr)).json()
            assert health["storage"]["archive_bucket"]["items"] == 2
            assert health["storage"]["total_images"] == 3

            cfg_upd = (
                await client.put(
                    "/api/v1/admin/config",
                    headers=hdr,
                    json={"warm_cache_ttl_days": 90},
                )
            ).json()
            assert cfg_upd["warm_cache_ttl_days"] == 90
