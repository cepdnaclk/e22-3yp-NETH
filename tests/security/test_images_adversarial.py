"""Adversarial security tests for image uploads, Pillow bombs, EXIF XSS, and Admin RBAC."""

from __future__ import annotations

import io
from pathlib import Path
import struct
import zlib

import httpx
import pytest

from neth_backend.config import BackendSettings
from neth_backend.main import create_app
from neth_backend.storage.object_store import AsyncS3SigV4Store


pytestmark = pytest.mark.security


def _make_png_bomb_header(width: int = 20000, height: int = 20000) -> bytes:
    """Construct a tiny PNG file whose IHDR declares 400M pixels (>25M MAX_IMAGE_PIXELS)."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


async def test_image_upload_rejects_bombs_corrupt_files_and_oversized(tmp_path: Path) -> None:
    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'img_sec.db'}",
        local_storage_dir=str(tmp_path / "buckets"),
        jwt_secret="image-security-secret-key-at-least-32-bytes!",
        cookie_secure=False,
        bootstrap_admin_email="admin@dwc.lk",
        bootstrap_admin_password="SuperAdmin!2026",
    )
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            login = await client.post(
                "/api/v1/auth/token",
                data={"username": "admin@dwc.lk", "password": "SuperAdmin!2026"},
            )
            hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}

            bomb_png = _make_png_bomb_header()
            corrupt_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF_TRUNCATED_GARBAGE"
            fake_script = b"#!/bin/bash\nwhoami\n"

            res = await client.post(
                "/api/v1/images/bulk",
                headers=hdr,
                data={
                    "default_node_id": "CAM-01",
                    "captured_at_overrides": (
                        '{"bomb.png":"2026-11-29T10:00:00Z",'
                        '"corrupt.jpg":"2026-11-29T10:00:00Z",'
                        '"script.jpg":"2026-11-29T10:00:00Z"}'
                    ),
                },
                files=[
                    ("files", ("bomb.png", bomb_png, "image/png")),
                    ("files", ("corrupt.jpg", corrupt_jpg, "image/jpeg")),
                    ("files", ("script.jpg", fake_script, "image/jpeg")),
                ],
            )
            assert res.status_code == 201
            body = res.json()
            assert body["ingested"] == 0
            assert body["rejected"] == 3


async def test_ranger_cannot_access_admin_endpoints_and_s3_blocks_xxe(tmp_path: Path) -> None:
    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'adm_sec.db'}",
        local_storage_dir=str(tmp_path / "buckets"),
        jwt_secret="admin-rbac-secret-key-at-least-32-bytes-long!",
        cookie_secure=False,
        bootstrap_admin_email="admin@dwc.lk",
        bootstrap_admin_password="SuperAdmin!2026",
    )
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            admin_tok = (
                await client.post(
                    "/api/v1/auth/token",
                    data={"username": "admin@dwc.lk", "password": "SuperAdmin!2026"},
                )
            ).json()["access_token"]
            await client.post(
                "/api/v1/users",
                headers={"Authorization": f"Bearer {admin_tok}"},
                json={
                    "email": "ranger@dwc.lk",
                    "name": "Ranger",
                    "password": "RangerField!2026",
                    "role": "RANGER",
                },
            )
            ranger_tok = (
                await client.post(
                    "/api/v1/auth/token",
                    data={"username": "ranger@dwc.lk", "password": "RangerField!2026"},
                )
            ).json()["access_token"]
            r_hdr = {"Authorization": f"Bearer {ranger_tok}"}

            for method, path, kwargs in (
                ("GET", "/api/v1/admin/config", {}),
                ("PUT", "/api/v1/admin/config", {"json": {"warm_cache_max_mb": 1}}),
                ("POST", "/api/v1/admin/storage/evict", {}),
                ("POST", "/api/v1/admin/storage/archive", {"json": {"older_than_days": 1}}),
                ("GET", "/api/v1/admin/health", {}),
                ("GET", "/api/v1/admin/quarantine", {}),
                ("GET", "/api/v1/admin/audit-logs", {}),
            ):
                resp = await client.request(method, path, headers=r_hdr, **kwargs)
                assert resp.status_code == 403, f"Expected 403 for {method} {path}"

            # Gallery LIKE wildcard escape
            wild = await client.get("/api/v1/images?species=%", headers=r_hdr)
            assert wild.status_code == 200
            assert wild.json()["total"] == 0

    # XXE XML guard on S3 ListObjectsV2
    def xxe_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text='<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><ListBucketResult/>',
        )

    xxe_client = httpx.AsyncClient(transport=httpx.MockTransport(xxe_handler))
    store = AsyncS3SigV4Store("http://minio:9000", "ak", "sk", http_client=xxe_client)
    try:
        with pytest.raises(ValueError, match="Unsafe XML"):
            await store.bucket_stats("neth-originals")
    finally:
        await xxe_client.aclose()
