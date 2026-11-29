"""Retrieval planner REST endpoints (FR-RET-01..05)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from neth_backend.db.models import Node, User
from neth_backend.security.middleware import client_ip_from_request
from neth_backend.security.rbac import get_db, require_ranger_or_admin
from neth_backend.services.planner import build_retrieval_plan, complete_node_retrieval

router = APIRouter(prefix="/planner", tags=["planner"])


class CompleteRetrievalRequest(BaseModel):
    notes: str | None = Field(default=None, max_length=255)


@router.get("/retrievals")
async def get_retrieval_plan(
    _user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[dict[str, Any]]:
    plan = await build_retrieval_plan(db)
    return [item.to_dict() for item in plan]


@router.post("/retrievals/{node_id}/complete")
async def mark_retrieval_complete(
    request: Request,
    node_id: str,
    user: Annotated[User, Depends(require_ranger_or_admin)],
    db: Annotated[AsyncSession, Depends(get_db)],
    body: CompleteRetrievalRequest | None = None,
) -> dict[str, Any]:
    res = await db.execute(select(Node).where(Node.node_id == node_id))
    node = res.scalar_one_or_none()
    if node is None:
        raise HTTPException(status_code=404, detail="Node not found")

    plan = await complete_node_retrieval(
        db,
        node=node,
        actor=user,
        notes=body.notes if body else None,
        ip_address=client_ip_from_request(request),
    )
    updated_item = next((p.to_dict() for p in plan if p.node_id == node_id), None)
    if updated_item is not None:
        request.app.state.realtime_hub.publish("planner_update", updated_item)
    return {"status": "completed", "node": updated_item, "plan": [p.to_dict() for p in plan]}
