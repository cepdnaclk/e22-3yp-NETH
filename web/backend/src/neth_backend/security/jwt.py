"""JWT access tokens, stream tickets, signed state tokens, and refresh token helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from typing import Any
import uuid

import jwt
from jwt import InvalidTokenError

from neth_backend.config import BackendSettings


class TokenValidationError(ValueError):
    """Raised on expired, forged, or malformed tokens."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_access_token(
    user_id: str,
    role: str,
    email: str,
    settings: BackendSettings,
) -> tuple[str, int]:
    now = _now()
    ttl_sec = settings.access_token_expire_minutes * 60
    payload: dict[str, Any] = {
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "sub": user_id,
        "role": role,
        "email": email,
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_sec)).timestamp()),
        "jti": str(uuid.uuid4()),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm="HS256")
    return token, ttl_sec


def decode_access_token(token: str, settings: BackendSettings) -> dict[str, Any]:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=["HS256"],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={"require": ["exp", "iss", "aud", "sub", "type", "role"]},
        )
    except InvalidTokenError as exc:
        raise TokenValidationError("Invalid or expired access token") from exc

    if claims.get("type") != "access":
        raise TokenValidationError("Token type is not access")
    return claims


def create_stream_ticket(
    user_id: str, role: str, settings: BackendSettings, ttl_sec: int = 30
) -> str:
    now = _now()
    payload = {
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "sub": user_id,
        "role": role,
        "type": "stream_ticket",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_sec)).timestamp()),
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_stream_ticket(ticket: str, settings: BackendSettings) -> dict[str, Any]:
    try:
        claims = jwt.decode(
            ticket,
            settings.jwt_secret,
            algorithms=["HS256"],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={"require": ["exp", "iss", "aud", "sub", "type", "role"]},
        )
    except InvalidTokenError as exc:
        raise TokenValidationError("Invalid or expired stream ticket") from exc
    if claims.get("type") != "stream_ticket":
        raise TokenValidationError("Token type is not stream_ticket")
    return claims


def generate_refresh_token() -> str:
    return secrets.token_urlsafe(32)


def hash_refresh_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def sign_ephemeral_token(
    data: dict[str, Any], settings: BackendSettings, ttl_sec: int = 300
) -> str:
    now = _now()
    payload = {
        **data,
        "iss": settings.jwt_issuer,
        "aud": "neth-ephemeral",
        "type": "ephemeral",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_sec)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def verify_ephemeral_token(token: str, settings: BackendSettings) -> dict[str, Any]:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=["HS256"],
            issuer=settings.jwt_issuer,
            audience="neth-ephemeral",
            options={"require": ["exp", "iss", "aud", "type"]},
        )
    except InvalidTokenError as exc:
        raise TokenValidationError("Invalid or expired OIDC state token") from exc
    if claims.get("type") != "ephemeral":
        raise TokenValidationError("Invalid ephemeral token type")
    return claims
