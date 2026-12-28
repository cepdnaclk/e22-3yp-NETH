"""Backend MQTT TLS subscriber & downlink publisher worker (FR-ING-01, FR-CMD-01)."""

from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import ssl
from typing import Any

import paho.mqtt.client as mqtt
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from neth_backend.config import BackendSettings
from neth_backend.realtime.hub import RealtimeHub

from .ingestion import ingest_mqtt_message, sweep_stale_nodes_and_gateways


class BackendMqttWorker:
    """Connects over TLS to Mosquitto, consumes uplink/quarantine/health/ack topics."""

    SUBSCRIBE_TOPICS = (
        ("neth/v1/uplink/+", 1),
        ("neth/v1/quarantine/+", 1),
        ("neth/v1/gateway/+/health", 1),
        ("neth/v1/command_ack/+", 1),
    )

    def __init__(
        self,
        settings: BackendSettings,
        session_factory: async_sessionmaker[AsyncSession],
        hub: RealtimeHub,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._hub = hub
        self._queue: asyncio.Queue[tuple[str, bytes] | None] = asyncio.Queue(maxsize=4096)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._running = False
        self._worker_task: asyncio.Task[None] | None = None
        self._sweeper_task: asyncio.Task[None] | None = None

        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id="neth-backend-ingestor",
            clean_session=False,
        )
        tls_ctx = ssl.create_default_context(
            ssl.Purpose.SERVER_AUTH,
            cafile=settings.mqtt_ca_cert,
        )
        tls_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if settings.mqtt_client_cert and settings.mqtt_client_key:
            tls_ctx.load_cert_chain(
                certfile=settings.mqtt_client_cert,
                keyfile=settings.mqtt_client_key,
            )
        if settings.mqtt_tls_insecure:
            tls_ctx.check_hostname = False
            tls_ctx.verify_mode = ssl.CERT_NONE
        self._client.tls_set_context(tls_ctx)
        self._client.reconnect_delay_set(min_delay=1, max_delay=30)
        self._client.on_connect = self._on_connect
        self._client.on_message = self._on_message

    def _on_connect(self, client: Any, userdata: Any, flags: Any, rc: Any, props: Any = None) -> None:
        for topic, qos in self.SUBSCRIBE_TOPICS:
            client.subscribe(topic, qos=qos)

    def _on_message(self, client: Any, userdata: Any, msg: Any) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(
                self._enqueue_nowait, (msg.topic, bytes(msg.payload))
            )

    def _enqueue_nowait(self, item: tuple[str, bytes]) -> None:
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            pass

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._running = True
        if self._settings.mqtt_enabled:
            self._client.connect_async(
                self._settings.mqtt_host, self._settings.mqtt_port, keepalive=30
            )
            self._client.loop_start()
        self._worker_task = asyncio.create_task(self._consume_loop())
        self._sweeper_task = asyncio.create_task(self._sweeper_loop())

    async def stop(self) -> None:
        self._running = False
        if self._settings.mqtt_enabled:
            self._client.loop_stop()
            with suppress(Exception):
                self._client.disconnect()
        await self._queue.put(None)
        for task in (self._worker_task, self._sweeper_task):
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def _consume_loop(self) -> None:
        while self._running:
            item = await self._queue.get()
            if item is None:
                break
            topic, raw = item
            try:
                async with self._session_factory() as db:
                    await ingest_mqtt_message(db, topic, raw, self._settings, hub=self._hub)
            except Exception:
                pass

    async def _sweeper_loop(self) -> None:
        while self._running:
            await asyncio.sleep(30.0)
            async with self._session_factory() as db:
                await sweep_stale_nodes_and_gateways(db, self._settings, hub=self._hub)

    async def publish_downlink(self, topic: str, payload: dict[str, Any]) -> bool:
        if not self._settings.mqtt_enabled:
            return True
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        info = self._client.publish(topic, payload=raw, qos=1)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            return False
        try:
            await asyncio.to_thread(info.wait_for_publish, 5.0)
            return info.is_published()
        except Exception:
            return False
