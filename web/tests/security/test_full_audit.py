"""Full-stack adversarial security audit & NFR-PERF-01 benchmark suite."""

from __future__ import annotations

from datetime import datetime, timezone
import io
from pathlib import Path
import time

import httpx
from PIL import Image as PILImage
import pytest

from neth_backend.config import BackendSettings
from neth_backend.main import create_app
from neth_backend.services.ingestion import ingest_mqtt_message


pytestmark = pytest.mark.security


def _jpeg_with_exif(desc: str, dt: str = "2026:11:29 10:00:00") -> bytes:
    img = PILImage.new("RGB", (320, 240), color=(20, 90, 40))
    exif = PILImage.Exif()
    exif[270] = desc
    exif[36867] = dt
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


async def test_full_rbac_matrix_headers_cors_exif_xss_and_perf(tmp_path: Path) -> None:
    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'audit.db'}",
        local_storage_dir=str(tmp_path / "buckets"),
        jwt_secret="full-security-audit-jwt-secret-key-32-bytes!",
        cookie_secure=False,
        cors_origins=["https://dashboard.dwc.lk"],
        bootstrap_admin_email="admin@dwc.lk",
        bootstrap_admin_password="SuperAdmin!2026",
    )
    app = create_app(cfg)

    async with app.router.lifespan_context(app):
        now = datetime(2026, 11, 29, 10, 0, 0, tzinfo=timezone.utc)
        async with app.state.session_factory() as db:
            await ingest_mqtt_message(
                db,
                "neth/v1/uplink/GW-01",
                {
                    "nid": "CAM-01",
                    "type": "TELEMETRY_HEARTBEAT",
                    "rtc": now.timestamp(),
                    "batt": 85,
                    "lat": 7.25,
                    "lng": 80.59,
                    "sto": 72,
                    "pcnt": 9,
                },
                cfg,
            )
            await ingest_mqtt_message(
                db,
                "neth/v1/uplink/GW-01",
                {
                    "nid": "CAM-01",
                    "type": "DETECTION_EVENT",
                    "rtc": now.timestamp() + 2,
                    "label": "elephas_maximus",
                    "conf": 0.95,
                },
                cfg,
            )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            admin_tok = (
                await client.post(
                    "/api/v1/auth/token",
                    data={"username": "admin@dwc.lk", "password": "SuperAdmin!2026"},
                )
            ).json()["access_token"]
            a_hdr = {"Authorization": f"Bearer {admin_tok}"}

            # Create active Ranger + disabled Ranger
            r_user = (
                await client.post(
                    "/api/v1/users",
                    headers=a_hdr,
                    json={
                        "email": "ranger@dwc.lk",
                        "name": "Active Ranger",
                        "password": "RangerField!2026",
                        "role": "RANGER",
                    },
                )
            ).json()
            r_tok = (
                await client.post(
                    "/api/v1/auth/token",
                    data={"username": "ranger@dwc.lk", "password": "RangerField!2026"},
                )
            ).json()["access_token"]
            r_hdr = {"Authorization": f"Bearer {r_tok}"}

            # 1. Exhaustive unauthenticated -> 401 matrix
            protected = [
                ("GET", "/api/v1/auth/me"),
                ("GET", "/api/v1/nodes"),
                ("GET", "/api/v1/telemetry"),
                ("GET", "/api/v1/detections"),
                ("GET", "/api/v1/alerts"),
                ("GET", "/api/v1/images"),
                ("GET", "/api/v1/analytics/trends"),
                ("GET", "/api/v1/planner/retrievals"),
                ("GET", "/api/v1/commands"),
                ("GET", "/api/v1/users"),
                ("GET", "/api/v1/admin/config"),
                ("GET", "/api/v1/admin/health"),
                ("GET", "/api/v1/admin/quarantine"),
            ]
            for method, path in protected:
                resp = await client.request(method, path)
                assert resp.status_code == 401, f"{method} {path} leaked unauthenticated"

            # 2. Privilege escalation matrix: RANGER -> 403 on all admin/user/ingest actions
            ranger_forbidden = [
                ("GET", "/api/v1/users", {}),
                ("POST", "/api/v1/users", {"json": {"email": "x@y.lk", "name": "x", "password": "Password!1234", "role": "SUPER_ADMIN"}}),
                ("PATCH", f"/api/v1/users/{r_user['id']}", {"json": {"role": "SUPER_ADMIN"}}),
                ("DELETE", f"/api/v1/users/{r_user['id']}", {}),
                ("GET", "/api/v1/admin/config", {}),
                ("PUT", "/api/v1/admin/config", {"json": {"warm_cache_max_mb": 1}}),
                ("POST", "/api/v1/admin/storage/evict", {}),
                ("POST", "/api/v1/admin/storage/archive", {"json": {"older_than_days": 1}}),
                ("GET", "/api/v1/admin/health", {}),
                ("GET", "/api/v1/admin/quarantine", {}),
                ("GET", "/api/v1/admin/audit-logs", {}),
                ("POST", "/api/v1/telemetry/ingest", {"json": {"topic": "t", "payload": {}}}),
            ]
            for method, path, kw in ranger_forbidden:
                resp = await client.request(method, path, headers=r_hdr, **kw)
                assert resp.status_code == 403, f"RANGER bypassed RBAC on {method} {path}"

            # 3. EXIF XSS injection in ImageDescription must NOT become a node_id
            xss_jpg = _jpeg_with_exif("<script>alert(1)</script>")
            up_xss = await client.post(
                "/api/v1/images/bulk",
                headers=r_hdr,
                files=[("files", ("xss.jpg", xss_jpg, "image/jpeg"))],
            )
            assert up_xss.status_code == 201
            assert up_xss.json()["needs_confirmation"] == 1
            assert up_xss.json()["ingested"] == 0

            # Upload clean image for perf & binary header verification
            clean_jpg = _jpeg_with_exif("CAM-01")
            up_clean = await client.post(
                "/api/v1/images/bulk",
                headers=r_hdr,
                files=[("files", ("clean.jpg", clean_jpg, "image/jpeg"))],
            )
            assert up_clean.json()["ingested"] == 1
            img_id = up_clean.json()["results"][0]["image_id"]

            # 4. Security headers & CORS origin enforcement
            cors_bad = await client.options(
                "/api/v1/nodes",
                headers={
                    "Origin": "https://evil.attacker.test",
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert "access-control-allow-origin" not in {
                k.lower() for k in cors_bad.headers
            }

            thumb_resp = await client.get(f"/api/v1/images/{img_id}/thumbnail", headers=r_hdr)
            assert thumb_resp.status_code == 200
            hdr_lower = {k.lower(): v for k, v in thumb_resp.headers.items()}
            assert hdr_lower["x-content-type-options"] == "nosniff"
            assert hdr_lower["x-frame-options"] == "DENY"
            assert "strict-transport-security" in hdr_lower
            assert "content-security-policy" in hdr_lower

            # 5. Disabled user immediate lockout
            await client.delete(f"/api/v1/users/{r_user['id']}", headers=a_hdr)
            assert (await client.get("/api/v1/nodes", headers=r_hdr)).status_code == 401

            # 6. NFR-PERF-01 cached view benchmarks (<200ms, well below 3s budget)
            for path in (
                "/api/v1/nodes",
                "/api/v1/detections",
                "/api/v1/images",
                f"/api/v1/images/{img_id}/thumbnail",
                "/api/v1/planner/retrievals",
            ):
                t0 = time.monotonic()
                resp = await client.get(path, headers=a_hdr)
                elapsed_ms = (time.monotonic() - t0) * 1000.0
                assert resp.status_code == 200
                assert elapsed_ms < 200.0, f"{path} took {elapsed_ms:.1f}ms"
