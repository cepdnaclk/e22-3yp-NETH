"""Super Admin user lifecycle and RBAC management endpoints (FR-ADM-01, FR-AUT-02)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.db.models import AuditLog, RefreshToken, User, new_uuid
from neth_backend.security.middleware import client_ip_from_request
from neth_backend.security.passwords import hash_password
from neth_backend.security.rbac import Role, get_db, require_super_admin

router = APIRouter(prefix="/users", tags=["users"])


class UserOut(BaseModel):
    id: str
    email: str
    name: str
    role: str
    is_active: bool
    created_at: datetime


class UserCreateRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=255)
    name: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=10, max_length=128)
    role: Role = Role.RANGER


class UserUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    role: Role | None = None
    is_active: bool | None = None


def _to_user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        name=user.name,
        role=user.role,
        is_active=user.is_active,
        created_at=user.created_at,
    )


@router.get("", response_model=list[UserOut])
async def list_users(
    _admin: Annotated[User, Depends(require_super_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[UserOut]:
    res = await db.execute(select(User).order_by(User.created_at.asc()))
    return [_to_user_out(u) for u in res.scalars().all()]


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(
    request: Request,
    payload: UserCreateRequest,
    admin: Annotated[User, Depends(require_super_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserOut:
    email = payload.email.strip().lower()
    if "@" not in email or "." not in email.split("@", 1)[-1]:
        raise HTTPException(status_code=422, detail="Invalid email address")

    existing = await db.execute(select(User).where(User.email == email))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="Email already registered")

    pw_hash = await hash_password(payload.password)
    user = User(
        id=new_uuid(),
        email=email,
        name=payload.name.strip(),
        role=payload.role.value,
        password_hash=pw_hash,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    db.add(
        AuditLog(
            actor_user_id=admin.id,
            action="USER_CREATED",
            entity_type="user",
            entity_id=user.id,
            details_json=json.dumps({"role": user.role, "email": user.email}),
            ip_address=client_ip_from_request(request),
        )
    )
    await db.commit()
    await db.refresh(user)
    return _to_user_out(user)


async def _ensure_another_active_admin_exists(
    db: AsyncSession, excluding_user_id: str
) -> None:
    count_res = await db.execute(
        select(func.count())
        .select_from(User)
        .where(
            User.role == Role.SUPER_ADMIN.value,
            User.is_active.is_(True),
            User.id != excluding_user_id,
        )
    )
    if int(count_res.scalar_one()) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot demote or disable the last active Super Admin",
        )


@router.patch("/{user_id}", response_model=UserOut)
async def update_user(
    request: Request,
    user_id: str,
    payload: UserUpdateRequest,
    admin: Annotated[User, Depends(require_super_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserOut:
    res = await db.execute(select(User).where(User.id == user_id))
    user = res.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    if user.role == Role.SUPER_ADMIN.value and (
        (payload.role is not None and payload.role != Role.SUPER_ADMIN)
        or payload.is_active is False
    ):
        await _ensure_another_active_admin_exists(db, user.id)

    changes: dict[str, object] = {}
    if payload.name is not None:
        user.name = payload.name.strip()
        changes["name"] = user.name
    if payload.role is not None:
        user.role = payload.role.value
        changes["role"] = user.role
    if payload.is_active is not None:
        user.is_active = payload.is_active
        changes["is_active"] = user.is_active
        if not payload.is_active:
            await db.execute(
                update(RefreshToken)
                .where(
                    RefreshToken.user_id == user.id,
                    RefreshToken.revoked_at.is_(None),
                )
                .values(revoked_at=datetime.now(timezone.utc))
            )

    db.add(
        AuditLog(
            actor_user_id=admin.id,
            action="USER_UPDATED",
            entity_type="user",
            entity_id=user.id,
            details_json=json.dumps(changes),
            ip_address=client_ip_from_request(request),
        )
    )
    await db.commit()
    await db.refresh(user)
    return _to_user_out(user)


@router.delete("/{user_id}", response_model=UserOut)
async def disable_user(
    request: Request,
    user_id: str,
    admin: Annotated[User, Depends(require_super_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserOut:
    res = await db.execute(select(User).where(User.id == user_id))
    user = res.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if user.role == Role.SUPER_ADMIN.value:
        await _ensure_another_active_admin_exists(db, user.id)

    user.is_active = False
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )
    db.add(
        AuditLog(
            actor_user_id=admin.id,
            action="USER_DISABLED",
            entity_type="user",
            entity_id=user.id,
            ip_address=client_ip_from_request(request),
        )
    )
    await db.commit()
    await db.refresh(user)
    return _to_user_out(user)
