"""Object storage abstraction with zero-bloat async AWS SigV4 S3/MinIO client."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
from pathlib import Path
import re
from typing import Protocol
from urllib.parse import quote, urlparse
import xml.etree.ElementTree as ET

import httpx

_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")


def _validate_bucket_and_key(bucket: str, key: str) -> None:
    if not _BUCKET_RE.match(bucket):
        raise ValueError(f"Invalid bucket name: {bucket!r}")
    if not key or key.startswith("/") or ".." in key.split("/") or "\x00" in key:
        raise ValueError(f"Unsafe object key: {key!r}")


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def sign_s3_request(
    method: str,
    endpoint: str,
    bucket: str,
    key: str,
    access_key: str,
    secret_key: str,
    region: str = "us-east-1",
    payload: bytes = b"",
    query_params: dict[str, str] | None = None,
    extra_headers: dict[str, str] | None = None,
    amz_date: datetime | None = None,
) -> tuple[str, dict[str, str]]:
    """Generate AWS Signature Version 4 headers for path-style S3/MinIO requests."""
    now = (amz_date or datetime.now(timezone.utc)).astimezone(timezone.utc)
    amz_timestamp = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")

    parsed = urlparse(endpoint.rstrip("/"))
    host = parsed.netloc
    path = f"/{bucket}/{quote(key, safe='/')}" if key else f"/{bucket}"

    q_items = sorted((query_params or {}).items())
    canonical_query = "&".join(
        f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in q_items
    )

    payload_hash = hashlib.sha256(payload).hexdigest()
    headers_lower: dict[str, str] = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_timestamp,
    }
    for k, v in (extra_headers or {}).items():
        headers_lower[k.lower()] = v.strip()

    sorted_hdrs = sorted(headers_lower.items())
    canonical_headers = "".join(f"{k}:{v}\n" for k, v in sorted_hdrs)
    signed_headers = ";".join(k for k, _ in sorted_hdrs)

    canonical_request = "\n".join(
        [
            method.upper(),
            path,
            canonical_query,
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )
    credential_scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_timestamp,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, "s3")
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(
        k_signing, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    auth_header = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )

    out_headers = {**{k: v for k, v in sorted_hdrs if k != "host"}, "Authorization": auth_header}
    url = f"{parsed.scheme}://{host}{path}"
    if canonical_query:
        url = f"{url}?{canonical_query}"
    return url, out_headers


class ObjectStore(Protocol):
    async def ensure_buckets(self, buckets: tuple[str, ...]) -> None: ...
    async def put_object(
        self, bucket: str, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> None: ...
    async def get_object(self, bucket: str, key: str) -> bytes | None: ...
    async def delete_object(self, bucket: str, key: str) -> bool: ...
    async def copy_object(
        self, src_bucket: str, src_key: str, dst_bucket: str, dst_key: str
    ) -> None: ...
    async def bucket_stats(self, bucket: str) -> dict[str, int]: ...
    async def close(self) -> None: ...


class AsyncS3SigV4Store:
    """Async S3/MinIO object store backed by httpx and AWS SigV4."""

    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        region: str = "us-east-1",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._access_key = access_key
        self._secret_key = secret_key
        self._region = region
        self._external_client = http_client
        self._client = http_client or httpx.AsyncClient(timeout=30.0)

    async def _request(
        self,
        method: str,
        bucket: str,
        key: str = "",
        payload: bytes = b"",
        query_params: dict[str, str] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        url, headers = sign_s3_request(
            method=method,
            endpoint=self._endpoint,
            bucket=bucket,
            key=key,
            access_key=self._access_key,
            secret_key=self._secret_key,
            region=self._region,
            payload=payload,
            query_params=query_params,
            extra_headers=extra_headers,
        )
        return await self._client.request(
            method, url, headers=headers, content=payload if payload else None
        )

    async def ensure_buckets(self, buckets: tuple[str, ...]) -> None:
        for b in buckets:
            _validate_bucket_and_key(b, "probe")
            head = await self._request("HEAD", b)
            if head.status_code == 404:
                put = await self._request("PUT", b)
                put.raise_for_status()

    async def put_object(
        self, bucket: str, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> None:
        _validate_bucket_and_key(bucket, key)
        resp = await self._request(
            "PUT", bucket, key, payload=data, extra_headers={"content-type": content_type}
        )
        resp.raise_for_status()

    async def get_object(self, bucket: str, key: str) -> bytes | None:
        _validate_bucket_and_key(bucket, key)
        resp = await self._request("GET", bucket, key)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.content

    async def delete_object(self, bucket: str, key: str) -> bool:
        _validate_bucket_and_key(bucket, key)
        resp = await self._request("DELETE", bucket, key)
        return resp.status_code in (200, 204)

    async def copy_object(
        self, src_bucket: str, src_key: str, dst_bucket: str, dst_key: str
    ) -> None:
        _validate_bucket_and_key(src_bucket, src_key)
        _validate_bucket_and_key(dst_bucket, dst_key)
        src_hdr = f"/{src_bucket}/{quote(src_key, safe='/')}"
        resp = await self._request(
            "PUT",
            dst_bucket,
            dst_key,
            extra_headers={"x-amz-copy-source": src_hdr},
        )
        resp.raise_for_status()

    async def bucket_stats(self, bucket: str) -> dict[str, int]:
        _validate_bucket_and_key(bucket, "probe")
        resp = await self._request("GET", bucket, query_params={"list-type": "2"})
        if resp.status_code == 404:
            return {"items": 0, "total_bytes": 0}
        resp.raise_for_status()
        text = resp.text
        if "<!DOCTYPE" in text or "<!ENTITY" in text:
            raise ValueError("Unsafe XML in S3 list response")
        root = ET.fromstring(text)
        items = 0
        total_bytes = 0
        for elem in root.iter():
            if elem.tag.endswith("Size") and elem.text:
                items += 1
                total_bytes += int(elem.text)
        return {"items": items, "total_bytes": total_bytes}

    async def close(self) -> None:
        if self._external_client is None:
            await self._client.aclose()


class LocalFsObjectStore:
    """Safe path-confined filesystem object store for local dev and testing."""

    def __init__(self, root_dir: Path | str) -> None:
        self._root = Path(root_dir).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _resolve(self, bucket: str, key: str) -> Path:
        _validate_bucket_and_key(bucket, key)
        target = (self._root / bucket / key).resolve()
        bucket_root = (self._root / bucket).resolve()
        if not target.is_relative_to(bucket_root):
            raise ValueError("Path traversal blocked in LocalFsObjectStore")
        return target

    async def ensure_buckets(self, buckets: tuple[str, ...]) -> None:
        for b in buckets:
            _validate_bucket_and_key(b, "probe")
            (self._root / b).mkdir(parents=True, exist_ok=True)

    async def put_object(
        self, bucket: str, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> None:
        target = self._resolve(bucket, key)
        await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(target.write_bytes, data)

    async def get_object(self, bucket: str, key: str) -> bytes | None:
        target = self._resolve(bucket, key)
        if not target.exists():
            return None
        return await asyncio.to_thread(target.read_bytes)

    async def delete_object(self, bucket: str, key: str) -> bool:
        target = self._resolve(bucket, key)
        if not target.exists():
            return False
        await asyncio.to_thread(target.unlink)
        return True

    async def copy_object(
        self, src_bucket: str, src_key: str, dst_bucket: str, dst_key: str
    ) -> None:
        data = await self.get_object(src_bucket, src_key)
        if data is None:
            raise FileNotFoundError(f"Missing source object {src_bucket}/{src_key}")
        await self.put_object(dst_bucket, dst_key, data)

    async def bucket_stats(self, bucket: str) -> dict[str, int]:
        _validate_bucket_and_key(bucket, "probe")
        b_dir = (self._root / bucket).resolve()
        if not b_dir.exists():
            return {"items": 0, "total_bytes": 0}

        def _walk() -> dict[str, int]:
            items = 0
            total = 0
            for p in b_dir.rglob("*"):
                if p.is_file():
                    items += 1
                    total += p.stat().st_size
            return {"items": items, "total_bytes": total}

        return await asyncio.to_thread(_walk)

    async def close(self) -> None:
        pass
