"""TLS MQTT bridge with store-and-forward offline buffering (FR-GW-02, FR-GW-05, FR-BUF-01..02)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
import json
from pathlib import Path
import ssl
from typing import Any, Protocol

import httpx
import paho.mqtt.client as mqtt

from .buffer import OfflineBuffer

MessageHandler = Callable[[str, bytes], Awaitable[None]]


class MqttTransport(Protocol):
    @property
    def is_connected(self) -> bool: ...
    async def connect(self) -> None: ...
    async def disconnect(self) -> None: ...
    async def publish(self, topic: str, payload: bytes, qos: int = 1) -> bool: ...
    def set_message_handler(self, handler: MessageHandler) -> None: ...


class PahoMqttTlsTransport:
    """Production MQTT over TLS 1.2+ client backed by paho-mqtt."""

    def __init__(
        self,
        client_id: str,
        host: str,
        port: int = 8883,
        ca_cert: Path | None = None,
        client_cert: Path | None = None,
        client_key: Path | None = None,
        subscribe_topics: tuple[str, ...] = (),
        tls_insecure: bool = False,
    ) -> None:
        self._host = host
        self._port = port
        self._subscribe_topics = subscribe_topics
        self._connected = False
        self._handler: MessageHandler | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            clean_session=False,
        )
        tls_ctx = ssl.create_default_context(
            ssl.Purpose.SERVER_AUTH,
            cafile=str(ca_cert) if ca_cert else None,
        )
        tls_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if client_cert and client_key:
            tls_ctx.load_cert_chain(
                certfile=str(client_cert), keyfile=str(client_key)
            )
        if tls_insecure:
            tls_ctx.check_hostname = False
            tls_ctx.verify_mode = ssl.CERT_NONE
        self._client.tls_set_context(tls_ctx)
        self._client.reconnect_delay_set(min_delay=1, max_delay=30)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message

    @property
    def is_connected(self) -> bool:
        return self._connected

    def set_message_handler(self, handler: MessageHandler) -> None:
        self._handler = handler

    def _on_connect(self, client: Any, userdata: Any, flags: Any, rc: Any, props: Any = None) -> None:
        self._connected = True
        for topic in self._subscribe_topics:
            client.subscribe(topic, qos=1)

    def _on_disconnect(self, client: Any, userdata: Any, flags: Any, rc: Any, props: Any = None) -> None:
        self._connected = False

    def _on_message(self, client: Any, userdata: Any, msg: Any) -> None:
        if self._handler is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(
                asyncio.create_task, self._handler(msg.topic, bytes(msg.payload))
            )

    async def connect(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._client.connect_async(self._host, self._port, keepalive=30)
        self._client.loop_start()

    async def disconnect(self) -> None:
        self._connected = False
        self._client.loop_stop()
        with suppress(Exception):
            self._client.disconnect()

    async def publish(self, topic: str, payload: bytes, qos: int = 1) -> bool:
        if not self._connected:
            return False
        info = self._client.publish(topic, payload=payload, qos=qos)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            return False
        try:
            await asyncio.to_thread(info.wait_for_publish, 5.0)
            return info.is_published()
        except Exception:
            return False


class HttpBackendTransport:
    """Brokerless HTTP relay transport posting gateway envelopes to FastAPI."""

    def __init__(
        self,
        backend_api_url: str,
        gateway_api_token: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = backend_api_url.rstrip("/")
        self._token = gateway_api_token
        self._external_client = http_client
        self._client = http_client or httpx.AsyncClient(timeout=10.0)
        self._handler: MessageHandler | None = None
        self._active = True

    @property
    def is_connected(self) -> bool:
        return self._active

    def set_message_handler(self, handler: MessageHandler) -> None:
        self._handler = handler

    async def connect(self) -> None:
        self._active = True

    async def disconnect(self) -> None:
        self._active = False
        if self._external_client is None:
            await self._client.aclose()

    async def publish(self, topic: str, payload: bytes, qos: int = 1) -> bool:
        if not self._active:
            return False
        headers: dict[str, str] = {}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            body = {"topic": topic, "payload": json.loads(payload.decode("utf-8"))}
            resp = await self._client.post(
                f"{self._base_url}/api/v1/telemetry/ingest",
                headers=headers,
                json=body,
            )
            return resp.status_code == 200
        except Exception:
            return False


class MqttBridge:
    """Publishes telemetry/detections live or buffers offline in FIFO order."""

    def __init__(self, transport: MqttTransport, buffer: OfflineBuffer) -> None:
        self._transport = transport
        self._buffer = buffer
        self._drain_lock = asyncio.Lock()

    @property
    def is_connected(self) -> bool:
        return self._transport.is_connected

    async def publish_or_buffer(
        self,
        topic: str,
        payload: dict[str, Any],
        device_rtc: int,
        gateway_received_at: str,
    ) -> bool:
        """Send immediately if online with empty backlog; otherwise enqueue to disk.

        Returns True if sent live, False if persisted to OfflineBuffer.
        """
        # Preserve strict chronological order by buffering whenever backlog exists.
        if self._transport.is_connected and self._buffer.uplink_depth() == 0:
            raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
            if await self._transport.publish(topic, raw, qos=1):
                return True

        await asyncio.to_thread(
            self._buffer.enqueue_uplink,
            topic,
            payload,
            device_rtc,
            gateway_received_at,
        )
        return False

    async def drain_buffer(self, batch_size: int = 100) -> int:
        """Flush buffered packets FIFO on reconnect without loss (FR-BUF-02)."""
        if not self._transport.is_connected:
            return 0

        drained_total = 0
        async with self._drain_lock:
            while self._transport.is_connected:
                batch = await asyncio.to_thread(self._buffer.peek_uplink_batch, batch_size)
                if not batch:
                    break
                acked_ids: list[int] = []
                failed_ids: list[int] = []
                for item in batch:
                    enriched = dict(item.payload)
                    enriched["replayed"] = True
                    enriched.setdefault("gateway_received_at", item.gateway_received_at)
                    raw = json.dumps(enriched, separators=(",", ":"), sort_keys=True).encode("utf-8")
                    if await self._transport.publish(item.topic, raw, qos=1):
                        acked_ids.append(item.id)
                    else:
                        failed_ids.append(item.id)
                        break

                if acked_ids:
                    await asyncio.to_thread(self._buffer.ack_uplink_ids, acked_ids)
                    drained_total += len(acked_ids)
                if failed_ids or not acked_ids:
                    if failed_ids:
                        await asyncio.to_thread(self._buffer.increment_uplink_attempts, failed_ids)
                    break
        return drained_total
