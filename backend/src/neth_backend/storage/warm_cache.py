"""Warm cache abstraction backed by Redis or in-memory store (FR-STO-02, FR-STO-04)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol

import redis.asyncio as aioredis


class WarmCache(Protocol):
    async def put_bytes(self, key: str, data: bytes, ttl_days: int | None) -> None: ...
    async def get_bytes(self, key: str) -> bytes | None: ...
    async def pin_key(self, key: str) -> None: ...
    async def set_ttl(self, key: str, ttl_days: int) -> None: ...
    async def delete_key(self, key: str) -> bool: ...
    async def stats(self) -> dict[str, int]: ...
    async def close(self) -> None: ...


class RedisWarmCache:
    """Async Redis warm cache supporting 180-day TTL and PERSIST pinning for starred entries."""

    PREFIX = "neth:warm:"

    def __init__(self, redis_url: str) -> None:
        self._client = aioredis.from_url(redis_url, decode_responses=False)

    def _k(self, key: str) -> str:
        return f"{self.PREFIX}{key}"

    async def put_bytes(self, key: str, data: bytes, ttl_days: int | None) -> None:
        full_key = self._k(key)
        if ttl_days is None:
            await self._client.set(full_key, data)
        else:
            await self._client.set(full_key, data, ex=max(1, ttl_days) * 86400)

    async def get_bytes(self, key: str) -> bytes | None:
        val = await self._client.get(self._k(key))
        return bytes(val) if val is not None else None

    async def pin_key(self, key: str) -> None:
        await self._client.persist(self._k(key))

    async def set_ttl(self, key: str, ttl_days: int) -> None:
        await self._client.expire(self._k(key), max(1, ttl_days) * 86400)

    async def delete_key(self, key: str) -> bool:
        deleted = await self._client.delete(self._k(key))
        return bool(deleted)

    async def stats(self) -> dict[str, int]:
        items = 0
        total_bytes = 0
        cursor = 0
        while True:
            cursor, keys = await self._client.scan(
                cursor=cursor, match=f"{self.PREFIX}*", count=200
            )
            if keys:
                vals = await self._client.mget(keys)
                for v in vals:
                    if v is not None:
                        items += 1
                        total_bytes += len(v)
            if cursor == 0:
                break
        return {"items": items, "total_bytes": total_bytes}

    async def close(self) -> None:
        await self._client.aclose()


@dataclass
class _MemEntry:
    data: bytes
    expires_at: datetime | None


class InMemoryWarmCache:
    """Deterministic in-memory warm cache for hermetic local testing."""

    def __init__(self) -> None:
        self._store: dict[str, _MemEntry] = {}

    def _purge_if_expired(self, key: str) -> None:
        entry = self._store.get(key)
        if entry and entry.expires_at and entry.expires_at <= datetime.now(timezone.utc):
            del self._store[key]

    async def put_bytes(self, key: str, data: bytes, ttl_days: int | None) -> None:
        exp = (
            None
            if ttl_days is None
            else datetime.now(timezone.utc) + timedelta(days=max(1, ttl_days))
        )
        self._store[key] = _MemEntry(data=data, expires_at=exp)

    async def get_bytes(self, key: str) -> bytes | None:
        self._purge_if_expired(key)
        entry = self._store.get(key)
        return entry.data if entry else None

    async def pin_key(self, key: str) -> None:
        entry = self._store.get(key)
        if entry:
            entry.expires_at = None

    async def set_ttl(self, key: str, ttl_days: int) -> None:
        entry = self._store.get(key)
        if entry:
            entry.expires_at = datetime.now(timezone.utc) + timedelta(
                days=max(1, ttl_days)
            )

    async def delete_key(self, key: str) -> bool:
        return self._store.pop(key, None) is not None

    async def stats(self) -> dict[str, int]:
        for k in list(self._store):
            self._purge_if_expired(k)
        return {
            "items": len(self._store),
            "total_bytes": sum(len(e.data) for e in self._store.values()),
        }

    async def close(self) -> None:
        self._store.clear()
