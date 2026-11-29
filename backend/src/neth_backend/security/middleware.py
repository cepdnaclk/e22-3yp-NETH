"""HTTP security headers middleware and sliding-window rate limiter."""

from __future__ import annotations

from collections import defaultdict, deque
from threading import Lock
import time

from fastapi import HTTPException, Request, Response, status
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach hardened security response headers to all API responses."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=63072000; includeSubDomains"
        )
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), camera=(), microphone=()"
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'",
        )
        response.headers.setdefault("Cache-Control", "no-store")
        return response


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
