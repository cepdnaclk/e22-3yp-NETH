"""Pure ASGI HTTP security headers middleware and sliding-window rate limiter."""

from __future__ import annotations

from collections import defaultdict, deque
from threading import Lock
import time

from fastapi import HTTPException, Request, status
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_SECURITY_HEADERS: list[tuple[bytes, bytes]] = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (b"strict-transport-security", b"max-age=63072000; includeSubDomains"),
    (b"permissions-policy", b"geolocation=(), camera=(), microphone=()"),
    (
        b"content-security-policy",
        b"default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'",
    ),
    (b"cache-control", b"no-store"),
]


class SecurityHeadersMiddleware:
    """Zero-buffering pure ASGI middleware attaching hardened response headers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                existing = {k.lower() for k, _ in raw_headers}
                for k, v in _SECURITY_HEADERS:
                    if k not in existing:
                        raw_headers.append((k, v))
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


class SlidingWindowRateLimiter:
    """Bounded in-memory sliding-window rate limiter."""

    def __init__(self, window_sec: float = 60.0) -> None:
        self._window_sec = window_sec
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()
        self._calls = 0

    def check(self, bucket: str, client_key: str, max_requests: int) -> None:
        now = time.monotonic()
        key = f"{bucket}:{client_key}"
        cutoff = now - self._window_sec
        with self._lock:
            q = self._buckets[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= max_requests:
                retry_after = max(1, int(self._window_sec - (now - q[0])))
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Rate limit exceeded",
                    headers={"Retry-After": str(retry_after)},
                )
            q.append(now)
            self._calls += 1
            if self._calls % 500 == 0:
                stale = [
                    k for k, v in self._buckets.items() if not v or v[-1] <= cutoff
                ]
                for k in stale:
                    del self._buckets[k]

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


def client_ip_from_request(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return "unknown"
