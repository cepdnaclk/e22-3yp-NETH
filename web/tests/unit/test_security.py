"""Unit tests for Argon2id passwords, JWT tokens, PKCE, and rate limiting."""

import base64
from datetime import datetime, timedelta, timezone
import hashlib

from fastapi import HTTPException
import jwt
import pytest

from neth_backend.config import BackendSettings
from neth_backend.security.jwt import (
    TokenValidationError,
    create_access_token,
    create_stream_ticket,
    decode_access_token,
    decode_stream_ticket,
)
from neth_backend.security.middleware import SlidingWindowRateLimiter
from neth_backend.security.oidc import generate_pkce_pair
from neth_backend.security.passwords import hash_password, verify_password


pytestmark = pytest.mark.unit


def _settings() -> BackendSettings:
    return BackendSettings(jwt_secret="unit-test-jwt-secret-key-at-least-32-bytes!")


async def test_argon2id_hash_and_constant_time_verify() -> None:
    pw_hash = await hash_password("RangerPass!2026")
    assert pw_hash.startswith("$argon2id$")
    assert await verify_password("RangerPass!2026", pw_hash) is True
    assert await verify_password("WrongPass!2026", pw_hash) is False
    assert await verify_password("AnyPass!2026", None) is False

    with pytest.raises(ValueError):
        await hash_password("short")


def test_jwt_access_and_stream_ticket_isolation() -> None:
    cfg = _settings()
    access, ttl = create_access_token("u-1", "RANGER", "r@dwc.lk", cfg)
    assert ttl == 900
    claims = decode_access_token(access, cfg)
    assert claims["sub"] == "u-1"
    assert claims["role"] == "RANGER"

    ticket = create_stream_ticket("u-1", "RANGER", cfg)
    t_claims = decode_stream_ticket(ticket, cfg)
    assert t_claims["sub"] == "u-1"

    # Stream ticket must NEVER work as an API bearer access token
    with pytest.raises(TokenValidationError):
        decode_access_token(ticket, cfg)

    # Expired token rejected
    expired = jwt.encode(
        {
            "iss": cfg.jwt_issuer,
            "aud": cfg.jwt_audience,
            "sub": "u-1",
            "role": "RANGER",
            "type": "access",
            "exp": int((datetime.now(timezone.utc) - timedelta(seconds=10)).timestamp()),
        },
        cfg.jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(TokenValidationError):
        decode_access_token(expired, cfg)


def test_pkce_s256_pair_and_rate_limiter() -> None:
    verifier, challenge = generate_pkce_pair()
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert challenge == expected

    rl = SlidingWindowRateLimiter(window_sec=60.0)
    rl.check("auth", "1.2.3.4", max_requests=2)
    rl.check("auth", "1.2.3.4", max_requests=2)
    with pytest.raises(HTTPException) as exc:
        rl.check("auth", "1.2.3.4", max_requests=2)
    assert exc.value.status_code == 429
