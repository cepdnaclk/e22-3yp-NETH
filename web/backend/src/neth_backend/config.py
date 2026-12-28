"""Externalized backend configuration (NFR-MNT-01)."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class BackendSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="NETH_", extra="ignore")

    environment: str = "production"
    database_url: str = "sqlite+aiosqlite:///./data/neth.db"
    redis_url: str | None = None

    s3_endpoint: str | None = None
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_region: str = "us-east-1"
    s3_originals_bucket: str = "neth-originals"
    s3_archive_bucket: str = "neth-archive"
    local_storage_dir: str = "data/storage"

    jwt_secret: str = Field(..., min_length=32)
    jwt_issuer: str = "neth-api"
    jwt_audience: str = "neth-dashboard"
    access_token_expire_minutes: int = Field(default=15, ge=1, le=120)
    refresh_token_expire_days: int = Field(default=7, ge=1, le=90)
    cookie_secure: bool = True

    cors_origins: list[str] = ["https://localhost:8443", "http://localhost:5173"]

    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = None
    bootstrap_admin_name: str = "System Super Admin"

    gateway_ingest_token: str = ""

    # External OIDC / Google SSO
    oidc_enabled: bool = False
    oidc_provider_name: str = "Google"
    oidc_discovery_url: str = (
        "https://accounts.google.com/.well-known/openid-configuration"
    )
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_redirect_uri: str = "https://localhost:8443/api/v1/auth/oidc/callback"
    oidc_frontend_redirect_uri: str = "https://localhost:8443/"
    oidc_auto_provision_enabled: bool = True
    oidc_allowed_domains: list[str] = []
    oidc_allow_private_issuer_for_testing: bool = False

    # MQTT over TLS
    mqtt_enabled: bool = False
    mqtt_host: str = "mosquitto"
    mqtt_port: int = 8883
    mqtt_ca_cert: str | None = None
    mqtt_client_cert: str | None = None
    mqtt_client_key: str | None = None
    mqtt_tls_insecure: bool = False

    # Operational policies
    heartbeat_cadence_sec: int = Field(default=900, ge=60, le=86400)
    low_battery_pct: float = Field(default=25.0, ge=1.0, le=99.0)
    critical_battery_pct: float = Field(default=15.0, ge=1.0, le=99.0)
    high_storage_pct: float = Field(default=85.0, ge=10.0, le=99.0)
    gateway_stale_sec: int = Field(default=120, ge=15, le=86400)
    warm_cache_max_mb: int = Field(default=256, ge=1, le=65536)
    warm_cache_ttl_days: int = Field(default=180, ge=1, le=3650)
    archive_after_days: int = Field(default=365, ge=1, le=3650)

    # Security throttling
    rate_limit_auth_per_min: int = Field(default=30, ge=1, le=5000)
    rate_limit_upload_per_min: int = Field(default=60, ge=1, le=5000)
