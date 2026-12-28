"""Container entrypoint running GatewayService + SD media watcher + local station HTTP."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from typing import AsyncIterator

import uvicorn

from .buffer import OfflineBuffer
from .config import GatewaySettings
from .hal import RadioTransport, SerialLoRaTransport, SimulatedMeshTransport
from .media_ingest import RemovableMediaWatcher, create_gateway_local_app
from .mqtt_bridge import HttpBackendTransport, MqttTransport, PahoMqttTlsTransport
from .service import GatewayService


def build_runtime(settings: GatewaySettings):
    buffer = OfflineBuffer(settings.buffer_db_path, max_entries=settings.max_buffer_entries)
    radio: RadioTransport
    if settings.use_simulator or not settings.serial_port:
        radio = SimulatedMeshTransport(
            fleet_secret=settings.fleet_secret_bytes,
            node_count=settings.sim_node_count,
            interval_sec=settings.sim_interval_sec,
            band_mhz=settings.radio_band_mhz,
            spreading_factor=settings.spreading_factor,
            auto_generate=settings.use_simulator,
        )
    else:
        radio = SerialLoRaTransport(
            port=settings.serial_port,
            baudrate=settings.serial_baud,
            band_mhz=settings.radio_band_mhz,
            spreading_factor=settings.spreading_factor,
        )

    mqtt_transport: MqttTransport
    if settings.use_http_bridge:
        mqtt_transport = HttpBackendTransport(
            backend_api_url=settings.backend_api_url,
            gateway_api_token=settings.gateway_api_token,
        )
    else:
        mqtt_transport = PahoMqttTlsTransport(
            client_id=f"neth-gw-{settings.gateway_id}",
            host=settings.mqtt_host,
            port=settings.mqtt_port,
            ca_cert=settings.mqtt_ca_cert,
            client_cert=settings.mqtt_client_cert,
            client_key=settings.mqtt_client_key,
            subscribe_topics=(f"neth/v1/downlink/{settings.gateway_id}",),
            tls_insecure=settings.mqtt_tls_insecure,
        )
    service = GatewayService(settings, radio, mqtt_transport, buffer)
    watcher = RemovableMediaWatcher(
        watch_dir=settings.media_watch_dir,
        staging_dir=settings.media_staging_dir,
        buffer=buffer,
        backend_api_url=settings.backend_api_url,
        gateway_api_token=settings.gateway_api_token,
    )
    local_app = create_gateway_local_app(service, watcher, settings.local_api_token)

    async def _watcher_loop() -> None:
        while True:
            await asyncio.to_thread(watcher.scan_once)
            await watcher.flush_pending_uploads()
            await asyncio.sleep(5.0)

    @asynccontextmanager
    async def lifespan(_app) -> AsyncIterator[None]:
        await service.start()
        watch_task = asyncio.create_task(_watcher_loop())
        try:
            yield
        finally:
            watch_task.cancel()
            with suppress(asyncio.CancelledError):
                await watch_task
            await service.stop()
            buffer.close()

    local_app.router.lifespan_context = lifespan
    return local_app


def main() -> None:
    settings = GatewaySettings()
    app = build_runtime(settings)
    uvicorn.run(
        app,
        host=settings.listen_host,
        port=settings.listen_port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
