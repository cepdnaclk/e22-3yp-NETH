"""FastAPI application factory for NETH Backend (FR-API-01..03)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from neth_backend.api.router import api_v1_router
from neth_backend.config import BackendSettings
from neth_backend.db.models import User, new_uuid
from neth_backend.db.session import create_db_engine, create_session_factory, init_db
from neth_backend.realtime.hub import RealtimeHub
from neth_backend.security.middleware import (
    SecurityHeadersMiddleware,
    SlidingWindowRateLimiter,
)
from neth_backend.security.oidc import OidcClient
from neth_backend.security.passwords import hash_password
from neth_backend.security.rbac import Role
from neth_backend.services.commands import CommandRegistry, DownlinkPublisher
from neth_backend.services.mqtt_worker import BackendMqttWorker
from neth_backend.storage.object_store import (
    AsyncS3SigV4Store,
    LocalFsObjectStore,
    ObjectStore,
)
from neth_backend.storage.tiering import TieredStorageManager
from neth_backend.storage.warm_cache import (
    InMemoryWarmCache,
    RedisWarmCache,
    WarmCache,
)


async def _bootstrap_admin(
    session_factory: async_sessionmaker[AsyncSession],
    settings: BackendSettings,
) -> None:
    if not settings.bootstrap_admin_email or not settings.bootstrap_admin_password:
        return
    email = settings.bootstrap_admin_email.strip().lower()
    async with session_factory() as db:
        res = await db.execute(select(User).where(User.email == email))
        if res.scalar_one_or_none() is None:
            pw_hash = await hash_password(settings.bootstrap_admin_password)
            db.add(
                User(
                    id=new_uuid(),
                    email=email,
                    name=settings.bootstrap_admin_name,
                    role=Role.SUPER_ADMIN.value,
                    password_hash=pw_hash,
                    is_active=True,
                )
            )
            await db.commit()


def create_app(
    settings: BackendSettings | None = None,
    oidc_http_client: httpx.AsyncClient | None = None,
    downlink_publisher: DownlinkPublisher | None = None,
    object_store: ObjectStore | None = None,
    warm_cache: WarmCache | None = None,
) -> FastAPI:
    cfg = settings or BackendSettings()
    engine = create_db_engine(cfg.database_url)
    session_factory = create_session_factory(engine)
    rate_limiter = SlidingWindowRateLimiter()
    oidc_client = OidcClient(cfg, http_client=oidc_http_client)
    realtime_hub = RealtimeHub()
    command_registry = CommandRegistry()
    mqtt_worker = BackendMqttWorker(cfg, session_factory, realtime_hub)

    if object_store is not None:
        resolved_store = object_store
    elif cfg.s3_endpoint:
        resolved_store = AsyncS3SigV4Store(
            endpoint=cfg.s3_endpoint,
            access_key=cfg.s3_access_key,
            secret_key=cfg.s3_secret_key,
            region=cfg.s3_region,
        )
    else:
        resolved_store = LocalFsObjectStore(cfg.local_storage_dir)

    if warm_cache is not None:
        resolved_cache = warm_cache
    elif cfg.redis_url:
        resolved_cache = RedisWarmCache(cfg.redis_url)
    else:
        resolved_cache = InMemoryWarmCache()

    storage_manager = TieredStorageManager(cfg, resolved_store, resolved_cache)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await init_db(engine)
        await _bootstrap_admin(session_factory, cfg)
        await storage_manager.ensure_ready()
        await mqtt_worker.start()
        try:
            yield
        finally:
            await mqtt_worker.stop()
            await resolved_cache.close()
            await resolved_store.close()
            await engine.dispose()

    app = FastAPI(
        title="NETH Backend API",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.rate_limiter = rate_limiter
    app.state.oidc_client = oidc_client
    app.state.realtime_hub = realtime_hub
    app.state.command_registry = command_registry
    app.state.mqtt_worker = mqtt_worker
    app.state.downlink_publisher = downlink_publisher or mqtt_worker.publish_downlink
    app.state.storage_manager = storage_manager

    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(api_v1_router)
    return app
