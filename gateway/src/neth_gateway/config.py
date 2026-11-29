"""Externalized configuration for NETH Gateway services (NFR-MNT-01)."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class GatewaySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="NETH_GW_", extra="ignore")

    gateway_id: str = Field(default="GW-01", pattern=r"^[A-Za-z0-9_-]{1,32}$")
    fleet_secret: str = Field(..., min_length=16)

    mqtt_host: str = "mosquitto"
    mqtt_port: int = Field(default=8883, ge=1, le=65535)
    mqtt_ca_cert: Path | None = None
    mqtt_client_cert: Path | None = None
    mqtt_client_key: Path | None = None
    mqtt_tls_insecure: bool = False

    buffer_db_path: Path = Path("data/gateway_buffer.db")
    max_buffer_entries: int = Field(default=50_000, ge=10, le=1_000_000)

    serial_port: str | None = None
    serial_baud: int = 115200

    media_watch_dir: Path = Path("data/sd_watch")
    media_staging_dir: Path = Path("data/media_staging")
    backend_api_url: str = "https://backend:8000"
    gateway_api_token: str = ""
    local_api_token: str = ""

    radio_band_mhz: float = 923.0
    spreading_factor: int = Field(default=9, ge=7, le=12)
    allow_dev_json: bool = False
    health_interval_sec: float = Field(default=30.0, gt=0.0)

    use_simulator: bool = False
    sim_node_count: int = Field(default=10, ge=1, le=200)
    sim_interval_sec: float = Field(default=2.0, gt=0.05)

    use_http_bridge: bool = False
    listen_host: str = "0.0.0.0"
    listen_port: int = Field(default=8080, ge=1, le=65535)

    @property
    def fleet_secret_bytes(self) -> bytes:
        return self.fleet_secret.encode("utf-8")
