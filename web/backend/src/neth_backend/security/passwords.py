"""Argon2id password hashing offloaded from the asyncio event loop (FR-AUT-03)."""

from __future__ import annotations

import asyncio

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

_HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4)
# Pre-computed dummy hash guarantees constant-time verification for unknown emails.
_DUMMY_HASH = _HASHER.hash("neth-constant-time-dummy-password-999")


def _hash_sync(password: str) -> str:
    return _HASHER.hash(password)


def _verify_sync(password: str, stored_hash: str | None) -> bool:
    target = stored_hash or _DUMMY_HASH
    try:
        ok = _HASHER.verify(target, password)
    except VerifyMismatchError:
        return False
    return bool(ok and stored_hash is not None)


async def hash_password(password: str) -> str:
    if len(password) < 10:
        raise ValueError("Password must be at least 10 characters")
    return await asyncio.to_thread(_hash_sync, password)


async def verify_password(password: str, stored_hash: str | None) -> bool:
    return await asyncio.to_thread(_verify_sync, password, stored_hash)


def needs_rehash(stored_hash: str) -> bool:
    return _HASHER.check_needs_rehash(stored_hash)
