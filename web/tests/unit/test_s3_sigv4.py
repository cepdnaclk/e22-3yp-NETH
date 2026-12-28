"""Unit tests for pure-Python async AWS SigV4 S3/MinIO client."""

from datetime import datetime, timezone
import re

import httpx
import pytest

from neth_backend.storage.object_store import AsyncS3SigV4Store, sign_s3_request


pytestmark = pytest.mark.unit


def test_sigv4_signature_deterministic_and_canonical() -> None:
    fixed_dt = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)
    url1, h1 = sign_s3_request(
        method="PUT",
        endpoint="http://minio:9000",
        bucket="neth-originals",
        key="orig/CAM-01/img1.jpg",
        access_key="minioadmin",
        secret_key="miniosecret123",
        region="us-east-1",
        payload=b"hello-s3",
        amz_date=fixed_dt,
    )
    url2, h2 = sign_s3_request(
        method="PUT",
        endpoint="http://minio:9000",
        bucket="neth-originals",
        key="orig/CAM-01/img1.jpg",
        access_key="minioadmin",
        secret_key="miniosecret123",
        region="us-east-1",
        payload=b"hello-s3",
        amz_date=fixed_dt,
    )
    assert url1 == "http://minio:9000/neth-originals/orig/CAM-01/img1.jpg"
    assert h1 == h2
    assert re.match(
        r"^AWS4-HMAC-SHA256 Credential=minioadmin/20261129/us-east-1/s3/aws4_request, "
        r"SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature=[0-9a-f]{64}$",
        h1["Authorization"],
    )


async def test_async_s3_store_crud_copy_and_stats() -> None:
    buckets: dict[str, dict[str, bytes]] = {}

    def s3_mock(request: httpx.Request) -> httpx.Response:
        parts = [p for p in request.url.path.split("/") if p]
        bucket = parts[0]
        key = "/".join(parts[1:])

        if request.method == "HEAD" and not key:
            return httpx.Response(200 if bucket in buckets else 404)
        if request.method == "PUT" and not key:
            buckets.setdefault(bucket, {})
            return httpx.Response(200)
        if request.method == "PUT" and key:
            copy_src = request.headers.get("x-amz-copy-source")
            if copy_src:
                sp = [p for p in copy_src.split("/") if p]
                sb, sk = sp[0], "/".join(sp[1:])
                buckets.setdefault(bucket, {})[key] = buckets[sb][sk]
            else:
                buckets.setdefault(bucket, {})[key] = request.content
            return httpx.Response(200)
        if request.method == "GET" and not key:
            objs = buckets.get(bucket, {})
            contents = "".join(
                f"<Contents><Key>{k}</Key><Size>{len(v)}</Size></Contents>"
                for k, v in objs.items()
            )
            xml = f'<?xml version="1.0"?><ListBucketResult>{contents}</ListBucketResult>'
            return httpx.Response(200, text=xml)
        if request.method == "GET" and key:
            val = buckets.get(bucket, {}).get(key)
            return httpx.Response(200, content=val) if val is not None else httpx.Response(404)
        if request.method == "DELETE" and key:
            buckets.get(bucket, {}).pop(key, None)
            return httpx.Response(204)
        return httpx.Response(400)

    client = httpx.AsyncClient(transport=httpx.MockTransport(s3_mock))
    store = AsyncS3SigV4Store("http://minio:9000", "ak", "sk", http_client=client)
    try:
        await store.ensure_buckets(("neth-originals", "neth-archive"))
        await store.put_object("neth-originals", "orig/N1/a.jpg", b"IMG_BYTES", "image/jpeg")
        assert await store.get_object("neth-originals", "orig/N1/a.jpg") == b"IMG_BYTES"
        await store.copy_object("neth-originals", "orig/N1/a.jpg", "neth-archive", "orig/N1/a.jpg")
        assert await store.delete_object("neth-originals", "orig/N1/a.jpg") is True
        assert await store.bucket_stats("neth-originals") == {"items": 0, "total_bytes": 0}
        assert await store.bucket_stats("neth-archive") == {"items": 1, "total_bytes": 9}

        with pytest.raises(ValueError, match="Unsafe object key"):
            await store.put_object("neth-originals", "../escape.jpg", b"bad")
    finally:
        await client.aclose()
