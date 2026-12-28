"""Real-time SSE & WebSocket stream endpoints (<1s map/feed push, FR-MAP-04)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.config import BackendSettings
from neth_backend.db.models import User
from neth_backend.realtime.hub import RealtimeHub
from neth_backend.security.jwt import TokenValidationError, decode_stream_ticket
from neth_backend.security.rbac import get_db, get_settings

router = APIRouter(prefix="/stream", tags=["stream"])


async def _validate_ticket_and_user(
    ticket: str, settings: BackendSettings, db: AsyncSession
) -> User:
    try:
        claims = decode_stream_ticket(ticket, settings)
    except TokenValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)
        ) from exc

    res = await db.execute(select(User).where(User.id == str(claims["sub"])))
    user = res.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Account inactive"
        )
    return user


@router.get("/events")
async def sse_events(
    request: Request,
    settings: Annotated[BackendSettings, Depends(get_settings)],
    db: Annotated[AsyncSession, Depends(get_db)],
    ticket: str = Query(..., min_length=10),
    max_events: int | None = Query(default=None, ge=1, le=1000),
) -> StreamingResponse:
    await _validate_ticket_and_user(ticket, settings, db)
    hub: RealtimeHub = request.app.state.realtime_hub

    async def _event_generator() -> AsyncIterator[str]:
        yield 'event: connected\ndata: {"status":"connected"}\n\n'
        sub = hub.subscribe()
        sent_events = 0
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(sub.__anext__(), timeout=15.0)
                    yield ev.format_sse()
                    sent_events += 1
                    if max_events is not None and sent_events >= max_events:
                        break
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            await sub.aclose()

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.websocket("/ws")
async def ws_events(websocket: WebSocket, ticket: str = Query(...)) -> None:
    settings: BackendSettings = websocket.app.state.settings
    async with websocket.app.state.session_factory() as db:
        try:
            await _validate_ticket_and_user(ticket, settings, db)
        except HTTPException:
            await websocket.close(code=1008)
            return

    await websocket.accept()
    hub: RealtimeHub = websocket.app.state.realtime_hub
    sub = hub.subscribe()
    try:
        async for ev in sub:
            await websocket.send_text(
                json.dumps({"type": ev.event_type, "ts": ev.ts, "data": ev.data})
            )
    except WebSocketDisconnect:
        pass
    finally:
        await sub.aclose()
