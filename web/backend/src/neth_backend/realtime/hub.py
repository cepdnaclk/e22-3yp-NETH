"""Real-time SSE and WebSocket event fan-out hub (<1s delivery, FR-MAP-04)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from typing import Any


@dataclass(frozen=True, slots=True)
class StreamEvent:
    event_id: int
    event_type: str
    data: dict[str, Any]
    ts: str

    def format_sse(self) -> str:
        payload = json.dumps(
            {"type": self.event_type, "ts": self.ts, "data": self.data},
            separators=(",", ":"),
        )
        return f"id: {self.event_id}\nevent: {self.event_type}\ndata: {payload}\n\n"


class RealtimeHub:
    """In-memory pub/sub hub with per-subscriber bounded queues."""

    def __init__(self, max_queue_size: int = 256) -> None:
        self._max_queue_size = max_queue_size
        self._subscribers: set[asyncio.Queue[StreamEvent]] = set()
        self._counter = 0

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        self._counter += 1
        ev = StreamEvent(
            event_id=self._counter,
            event_type=event_type,
            data=data,
            ts=datetime.now(timezone.utc).isoformat(),
        )
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass

    async def subscribe(self) -> AsyncIterator[StreamEvent]:
        queue: asyncio.Queue[StreamEvent] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.add(queue)
        try:
            while True:
                ev = await queue.get()
                yield ev
        finally:
            self._subscribers.discard(queue)
