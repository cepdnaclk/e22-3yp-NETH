"""Versioned v1 API router aggregator (FR-API-01)."""

from fastapi import APIRouter

from .admin import router as admin_router
from .alerts import router as alerts_router
from .analytics import router as analytics_router
from .auth import router as auth_router
from .commands import router as commands_router
from .detections import router as detections_router
from .images import router as images_router
from .nodes import router as nodes_router
from .planner import router as planner_router
from .stream import router as stream_router
from .telemetry import router as telemetry_router
from .users import router as users_router

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(auth_router)
api_v1_router.include_router(users_router)
api_v1_router.include_router(nodes_router)
api_v1_router.include_router(telemetry_router)
api_v1_router.include_router(detections_router)
api_v1_router.include_router(alerts_router)
api_v1_router.include_router(images_router)
api_v1_router.include_router(analytics_router)
api_v1_router.include_router(planner_router)
api_v1_router.include_router(commands_router)
api_v1_router.include_router(admin_router)
api_v1_router.include_router(stream_router)
