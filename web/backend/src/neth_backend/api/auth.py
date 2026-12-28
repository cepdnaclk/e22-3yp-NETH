"""Authentication endpoints: OAuth2 password + refresh rotation + OIDC/Google SSO."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hmac
import json
import secrets
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.config import BackendSettings
from neth_backend.db.models import AuditLog, RefreshToken, User, new_uuid
from neth_backend.security.jwt import (
    TokenValidationError,
    create_access_token,
    create_stream_ticket,
    generate_refresh_token,
    hash_refresh_token,
    sign_ephemeral_token,
    verify_ephemeral_token,
)
from neth_backend.security.middleware import client_ip_from_request
from neth_backend.security.oidc import OidcClient, OidcError, generate_pkce_pair
from neth_backend.security.passwords import verify_password
from neth_backend.security.rbac import (
    Role,
    get_current_user,
    get_db,
    get_settings,
)

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE_NAME = "neth_refresh_token"
OIDC_TX_COOKIE_NAME = "neth_oidc_tx"


class UserSummary(BaseModel):
    id: str
    email: str
    name: str
    role: str
    is_active: bool


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    refresh_token: str
    user: UserSummary


class RefreshRequest(BaseModel):
    refresh_token: str | None = None


def _set_refresh_cookie(
    response: Response, raw_token: str, settings: BackendSettings
) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.refresh_token_expire_days * 86400,
        path="/api/v1/auth",
    )


def _clear_refresh_cookie(response: Response, settings: BackendSettings) -> None:
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/api/v1/auth",
    )


async def _issue_session_tokens(
    db: AsyncSession,
    user: User,
    settings: BackendSettings,
    family_id: str | None = None,
) -> tuple[TokenResponse, RefreshToken]:
    access_token, expires_in = create_access_token(
        user.id, user.role, user.email, settings
    )
    raw_refresh = generate_refresh_token()
    now = datetime.now(timezone.utc)
    rt = RefreshToken(
        id=new_uuid(),
        token_hash=hash_refresh_token(raw_refresh),
        family_id=family_id or new_uuid(),
        user_id=user.id,
        expires_at=now + timedelta(days=settings.refresh_token_expire_days),
    )
    db.add(rt)
    resp = TokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        refresh_token=raw_refresh,
        user=UserSummary(
            id=user.id,
            email=user.email,
            name=user.name,
            role=user.role,
            is_active=user.is_active,
        ),
    )
    return resp, rt


@router.get("/providers")
async def auth_providers(
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> dict[str, Any]:
    return {
        "password": True,
        "oidc_enabled": settings.oidc_enabled,
        "oidc_provider_name": settings.oidc_provider_name,
    }


@router.post("/token", response_model=TokenResponse)
async def login_oauth2(
    request: Request,
    response: Response,
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TokenResponse:
    ip = client_ip_from_request(request)
    request.app.state.rate_limiter.check("auth", ip, settings.rate_limit_auth_per_min)

    email = form_data.username.strip().lower()
    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()

    valid = await verify_password(
        form_data.password, user.password_hash if user else None
    )
    if not valid or user is None or not user.is_active:
        db.add(
            AuditLog(
                actor_user_id=user.id if user else None,
                action="LOGIN_FAILED",
                entity_type="user",
                entity_id=email[:64],
                details_json=json.dumps({"reason": "invalid_or_inactive"}),
                ip_address=ip,
            )
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token_resp, _ = await _issue_session_tokens(db, user, settings)
    db.add(
        AuditLog(
            actor_user_id=user.id,
            action="LOGIN_SUCCESS",
            entity_type="user",
            entity_id=user.id,
            ip_address=ip,
        )
    )
    await db.commit()
    _set_refresh_cookie(response, token_resp.refresh_token, settings)
    return token_resp


@router.post("/refresh", response_model=TokenResponse)
async def refresh_session(
    request: Request,
    response: Response,
    settings: Annotated[BackendSettings, Depends(get_settings)],
    db: Annotated[AsyncSession, Depends(get_db)],
    body: RefreshRequest | None = None,
    neth_refresh_token: Annotated[str | None, Cookie()] = None,
) -> TokenResponse:
    ip = client_ip_from_request(request)
    request.app.state.rate_limiter.check("auth", ip, settings.rate_limit_auth_per_min)

    raw_token = (body.refresh_token if body and body.refresh_token else None) or neth_refresh_token
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing refresh token",
        )

    token_hash = hash_refresh_token(raw_token)
    res = await db.execute(
        select(RefreshToken).where(RefreshToken.token_hash == token_hash)
    )
    rt = res.scalar_one_or_none()
    if rt is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        )

    now = datetime.now(timezone.utc)
    if rt.revoked_at is not None:
        # Refresh token reuse detected -> revoke entire token family immediately!
        await db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.family_id == rt.family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        db.add(
            AuditLog(
                actor_user_id=rt.user_id,
                action="REFRESH_TOKEN_REUSE_DETECTED",
                entity_type="refresh_token",
                entity_id=rt.family_id,
                ip_address=ip,
            )
        )
        await db.commit()
        _clear_refresh_cookie(response, settings)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token reuse detected; session revoked",
        )

    if rt.expires_at <= now:
        rt.revoked_at = now
        await db.commit()
        _clear_refresh_cookie(response, settings)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token expired",
        )

    user_res = await db.execute(select(User).where(User.id == rt.user_id))
    user = user_res.scalar_one_or_none()
    if user is None or not user.is_active:
        await db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.family_id == rt.family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        await db.commit()
        _clear_refresh_cookie(response, settings)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account inactive",
        )

    token_resp, new_rt = await _issue_session_tokens(
        db, user, settings, family_id=rt.family_id
    )
    rt.revoked_at = now
    rt.replaced_by_id = new_rt.id
    await db.commit()
    _set_refresh_cookie(response, token_resp.refresh_token, settings)
    return token_resp


@router.post("/logout")
async def logout(
    response: Response,
    settings: Annotated[BackendSettings, Depends(get_settings)],
    db: Annotated[AsyncSession, Depends(get_db)],
    body: RefreshRequest | None = None,
    neth_refresh_token: Annotated[str | None, Cookie()] = None,
) -> dict[str, str]:
    raw_token = (body.refresh_token if body and body.refresh_token else None) or neth_refresh_token
    if raw_token:
        token_hash = hash_refresh_token(raw_token)
        await db.execute(
            update(RefreshToken)
            .where(RefreshToken.token_hash == token_hash, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=datetime.now(timezone.utc))
        )
        await db.commit()
    _clear_refresh_cookie(response, settings)
    return {"status": "logged_out"}


@router.get("/me", response_model=UserSummary)
async def get_me(
    current_user: Annotated[User, Depends(get_current_user)],
) -> UserSummary:
    return UserSummary(
        id=current_user.id,
        email=current_user.email,
        name=current_user.name,
        role=current_user.role,
        is_active=current_user.is_active,
    )


@router.post("/stream-ticket")
async def issue_stream_ticket(
    current_user: Annotated[User, Depends(get_current_user)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> dict[str, Any]:
    ticket = create_stream_ticket(current_user.id, current_user.role, settings, ttl_sec=30)
    return {"ticket": ticket, "expires_in": 30}


@router.get("/oidc/authorize")
async def oidc_authorize(
    request: Request,
    settings: Annotated[BackendSettings, Depends(get_settings)],
    mode: str = Query(default="redirect"),
) -> Response:
    if not settings.oidc_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="OIDC SSO is not enabled",
        )
    ip = client_ip_from_request(request)
    request.app.state.rate_limiter.check("auth", ip, settings.rate_limit_auth_per_min)

    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier, challenge = generate_pkce_pair()

    oidc_client: OidcClient = request.app.state.oidc_client
    try:
        authorize_url = await oidc_client.build_authorize_url(state, nonce, challenge)
    except OidcError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    tx_cookie = sign_ephemeral_token(
        {"state": state, "nonce": nonce, "verifier": verifier},
        settings,
        ttl_sec=300,
    )
    resp: Response
    if mode == "json":
        resp = JSONResponse({"authorize_url": authorize_url, "state": state})
    else:
        resp = RedirectResponse(authorize_url, status_code=status.HTTP_302_FOUND)

    resp.set_cookie(
        key=OIDC_TX_COOKIE_NAME,
        value=tx_cookie,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=300,
        path="/api/v1/auth/oidc",
    )
    return resp


@router.get("/oidc/callback")
async def oidc_callback(
    request: Request,
    settings: Annotated[BackendSettings, Depends(get_settings)],
    db: Annotated[AsyncSession, Depends(get_db)],
    code: str = Query(..., min_length=1, max_length=2048),
    state: str = Query(..., min_length=1, max_length=512),
    mode: str = Query(default="redirect"),
    neth_oidc_tx: Annotated[str | None, Cookie()] = None,
) -> Response:
    if not settings.oidc_enabled:
        raise HTTPException(status_code=404, detail="OIDC SSO is not enabled")
    ip = client_ip_from_request(request)
    request.app.state.rate_limiter.check("auth", ip, settings.rate_limit_auth_per_min)

    if not neth_oidc_tx:
        raise HTTPException(status_code=400, detail="Missing OIDC transaction cookie")

    try:
        tx = verify_ephemeral_token(neth_oidc_tx, settings)
    except TokenValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not hmac.compare_digest(str(tx.get("state", "")), state):
        raise HTTPException(status_code=400, detail="Invalid OIDC state parameter")

    oidc_client: OidcClient = request.app.state.oidc_client
    try:
        claims = await oidc_client.exchange_and_verify(
            code=code,
            code_verifier=str(tx["verifier"]),
            expected_nonce=str(tx["nonce"]),
        )
    except OidcError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    if settings.oidc_allowed_domains:
        domain = claims.email.rsplit("@", 1)[-1].lower()
        allowed = {d.lower() for d in settings.oidc_allowed_domains}
        if domain not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Email domain not permitted",
            )

    res = await db.execute(
        select(User).where(
            or_(
                (User.oidc_sub == claims.sub) & (User.oidc_issuer == claims.issuer),
                User.email == claims.email,
            )
        )
    )
    user = res.scalar_one_or_none()
    if user is None:
        if not settings.oidc_auto_provision_enabled:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account is not provisioned for OIDC access",
            )
        user = User(
            id=new_uuid(),
            email=claims.email,
            name=claims.name,
            role=Role.RANGER.value,
            password_hash=None,
            oidc_sub=claims.sub,
            oidc_issuer=claims.issuer,
            is_active=True,
        )
        db.add(user)
        await db.flush()
    else:
        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User account is disabled",
            )
        if user.oidc_sub is None:
            user.oidc_sub = claims.sub
            user.oidc_issuer = claims.issuer

    token_resp, _ = await _issue_session_tokens(db, user, settings)
    db.add(
        AuditLog(
            actor_user_id=user.id,
            action="OIDC_LOGIN_SUCCESS",
            entity_type="user",
            entity_id=user.id,
            details_json=json.dumps({"issuer": claims.issuer}),
            ip_address=ip,
        )
    )
    await db.commit()

    accept = request.headers.get("accept", "")
    if mode == "json" or "application/json" in accept:
        resp: Response = JSONResponse(token_resp.model_dump())
    else:
        resp = RedirectResponse(
            settings.oidc_frontend_redirect_uri,
            status_code=status.HTTP_302_FOUND,
        )
    resp.delete_cookie(
        key=OIDC_TX_COOKIE_NAME,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/api/v1/auth/oidc",
    )
    _set_refresh_cookie(resp, token_resp.refresh_token, settings)
    return resp
