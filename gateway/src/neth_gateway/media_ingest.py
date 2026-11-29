"""SD/USB-C local media watcher and bulk upload station (FR-GW-03, FR-IMG-01..02)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile, status
import httpx

from .buffer import OfflineBuffer

MAX_UPLOAD_FILE_BYTES = 15 * 1024 * 1024
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def is_valid_image_magic(data: bytes) -> bool:
    """Validate image magic bytes (JPEG, PNG, WEBP) before touching Pillow."""
    if data.startswith(b"\xff\xd8\xff"):
        return True
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return False


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _infer_node_from_relpath(rel_path: Path) -> str | None:
    parts = rel_path.parts
    if len(parts) >= 2 and parts[0].replace("-", "").replace("_", "").isalnum():
        return parts[0][:8]
    stem = rel_path.stem
    if "_" in stem:
        prefix = stem.split("_", 1)[0]
        if 1 <= len(prefix) <= 8 and prefix.replace("-", "").isalnum():
            return prefix
    return None


class RemovableMediaWatcher:
    """Safely scans mounted SD/USB media directories and forwards images to backend."""

    def __init__(
        self,
        watch_dir: Path,
        staging_dir: Path,
        buffer: OfflineBuffer,
        backend_api_url: str,
        gateway_api_token: str = "",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._watch_dir = Path(watch_dir)
        self._staging_dir = Path(staging_dir)
        self._watch_dir.mkdir(parents=True, exist_ok=True)
        self._staging_dir.mkdir(parents=True, exist_ok=True)
        self._buffer = buffer
        self._backend_api_url = backend_api_url.rstrip("/")
        self._gateway_api_token = gateway_api_token
        self._external_client = http_client
        self._seen_checksums: set[str] = set()
        self.rejected_paths: list[str] = []

    def scan_once(self) -> list[int]:
        """Scan watch_dir for safe image files, stage them, and enqueue for upload."""
        watch_root = self._watch_dir.resolve()
        queued_ids: list[int] = []

        for root, dirs, files in os.walk(watch_root, followlinks=False):
            # Refuse descending into symlinked directories
            dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
            for fname in files:
                candidate = Path(root) / fname
                if candidate.is_symlink():
                    self.rejected_paths.append(str(candidate))
                    continue
                try:
                    resolved = candidate.resolve(strict=True)
                except OSError:
                    self.rejected_paths.append(str(candidate))
                    continue

                if not resolved.is_relative_to(watch_root):
                    self.rejected_paths.append(str(candidate))
                    continue

                if resolved.suffix.lower() not in ALLOWED_EXTENSIONS:
                    continue

                size = resolved.stat().st_size
                if size <= 0 or size > MAX_UPLOAD_FILE_BYTES:
                    self.rejected_paths.append(str(candidate))
                    continue

                data = resolved.read_bytes()
                if not is_valid_image_magic(data):
                    self.rejected_paths.append(str(candidate))
                    continue

                digest = _sha256_hex(data)
                if digest in self._seen_checksums:
                    continue
                self._seen_checksums.add(digest)

                staged_name = f"{digest}{resolved.suffix.lower()}"
                staged_path = self._staging_dir / staged_name
                if not staged_path.exists():
                    staged_path.write_bytes(data)

                rel = resolved.relative_to(watch_root)
                inferred_node = _infer_node_from_relpath(rel)
                mtime_iso = datetime.fromtimestamp(
                    resolved.stat().st_mtime, tz=timezone.utc
                ).isoformat()
                row_id = self._buffer.enqueue_image(
                    file_path=str(staged_path),
                    checksum_sha256=digest,
                    node_id=inferred_node,
                    captured_at=mtime_iso,
                )
                queued_ids.append(row_id)

        return queued_ids

    async def flush_pending_uploads(self, limit: int = 20) -> int:
        """Forward queued staged images to Backend REST bulk endpoint."""
        batch = await asyncio.to_thread(self._buffer.peek_image_batch, limit)
        if not batch:
            return 0

        headers: dict[str, str] = {}
        if self._gateway_api_token:
            headers["Authorization"] = f"Bearer {self._gateway_api_token}"

        acked_ids: list[int] = []
        client = self._external_client or httpx.AsyncClient(timeout=30.0)
        owns_client = self._external_client is None
        try:
            for item in batch:
                p = Path(item.file_path)
                if not p.exists():
                    acked_ids.append(item.id)
                    continue
                data = await asyncio.to_thread(p.read_bytes)
                form_data: dict[str, str] = {}
                if item.node_id:
                    form_data["default_node_id"] = item.node_id
                if item.captured_at:
                    form_data["captured_at_overrides"] = json.dumps(
                        {p.name: item.captured_at}
                    )
                resp = await client.post(
                    f"{self._backend_api_url}/api/v1/images/bulk",
                    headers=headers,
                    data=form_data,
                    files=[("files", (p.name, data, "image/jpeg"))],
                )
                if resp.status_code in (200, 201):
                    acked_ids.append(item.id)
                else:
                    break
        except httpx.HTTPError:
            pass
        finally:
            if owns_client:
                await client.aclose()

        if acked_ids:
            await asyncio.to_thread(self._buffer.ack_image_ids, acked_ids)
        return len(acked_ids)


def create_gateway_local_app(
    gateway_service: Any,
    media_watcher: RemovableMediaWatcher,
    local_api_token: str,
) -> FastAPI:
    """Create the local field-station HTTP app for SD/USB-C ingestion (FR-GW-03)."""
    app = FastAPI(title="NETH Gateway Station", version="1.0.0")

    def _require_station_token(authorization: str | None = Header(default=None)) -> None:
        if not local_api_token:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Gateway local upload token not configured",
            )
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing station bearer token",
            )
        presented = authorization.removeprefix("Bearer ").strip()
        if not hmac.compare_digest(presented, local_api_token):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid station token",
            )

    @app.get("/local/health")
    async def local_health() -> dict[str, Any]:
        return gateway_service.get_health_snapshot()

    @app.get("/local/buffer")
    async def local_buffer(authorization: str | None = Header(default=None)) -> dict[str, int]:
        _require_station_token(authorization)
        return {
            "uplink_depth": gateway_service.buffer.uplink_depth(),
            "image_depth": gateway_service.buffer.image_depth(),
            "total_depth": gateway_service.buffer.depth(),
        }

    @app.post("/local/ingest/images")
    async def local_ingest_images(
        files: list[UploadFile] = File(...),
        default_node_id: str | None = Form(default=None),
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_station_token(authorization)
        if len(files) > 100:
            raise HTTPException(status_code=400, detail="Batch limit is 100 files")

        staged_ids: list[int] = []
        rejected: list[str] = []
        for upload in files:
            raw = await upload.read(MAX_UPLOAD_FILE_BYTES + 1)
            safe_name = Path(upload.filename or "upload.jpg").name
            if len(raw) == 0 or len(raw) > MAX_UPLOAD_FILE_BYTES or not is_valid_image_magic(raw):
                rejected.append(safe_name)
                continue
            digest = _sha256_hex(raw)
            ext = Path(safe_name).suffix.lower()
            if ext not in ALLOWED_EXTENSIONS:
                ext = ".jpg"
            staged_path = media_watcher._staging_dir / f"{digest}{ext}"
            await asyncio.to_thread(staged_path.write_bytes, raw)
            row_id = await asyncio.to_thread(
                gateway_service.buffer.enqueue_image,
                str(staged_path),
                digest,
                default_node_id,
                None,
            )
            staged_ids.append(row_id)

        flushed = await media_watcher.flush_pending_uploads()
        return {
            "staged_count": len(staged_ids),
            "flushed_count": flushed,
            "rejected_files": rejected,
            "remaining_image_buffer": gateway_service.buffer.image_depth(),
        }

    return app
