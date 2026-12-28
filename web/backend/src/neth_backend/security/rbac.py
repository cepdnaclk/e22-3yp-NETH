"""Server-enforced Role-Based Access Control (FR-AUT-02, FR-AUT-04)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from enum import Enum
import hmac
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.config import BackendSettings
from neth_backend.db.models import User

from .jwt import TokenValidationError, decode_access_token


class Role(str, Enum):
    SUPER_ADMIN = "SUPER_ADMIN"
    RANGER = "RANGER"


oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token", auto_error=False)


def get_settings(request: Request) -> BackendSettings:
    return request.app.state.settings


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session


async def get_current_user(
    token: Annotated[str | None, Depends(oauth2_scheme)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        claims = decode_access_token(token, settings)
    except TokenValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user_id = str(claims["sub"])
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account inactive or not found",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


async def require_ranger_or_admin(
    user: Annotated[User, Depends(get_current_user)],
) -> User:
    if user.role not in (Role.RANGER.value, Role.SUPER_ADMIN.value):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient role permissions",
        )
    return user


async def require_super_admin(
    user: Annotated[User, Depends(get_current_user)],
) -> User:
    if user.role != Role.SUPER_ADMIN.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super Admin role required",
        )
    return user


async def get_upload_actor(
    token: Annotated[str | None, Depends(oauth2_scheme)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> User | str:
    """Allow authenticated Ranger/Admin user OR provisioned Gateway ingestion token."""
    if token and settings.gateway_ingest_token and hmac.compare_digest(
        token, settings.gateway_ingest_token
    ):
        return "gateway_station"
    return await require_ranger_or_admin(await get_current_user(token, settings, db))
