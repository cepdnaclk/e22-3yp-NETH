"""Unit tests for retrieval planner scoring and extensible downlink command registry."""

from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
import pytest

from neth_backend.db.models import Node, Telemetry
from neth_backend.services.commands import CommandRegistry
from neth_backend.services.planner import compute_node_plan
from neth_proto import CommandCode


pytestmark = pytest.mark.unit


def test_planner_computes_eta_and_resets_score() -> None:
    t0 = datetime(2026, 11, 29, 8, 0, tzinfo=timezone.utc)
    node = Node(
        node_id="CAM-01",
        type="camera",
        lat=7.25,
        lng=80.59,
        status="online",
        battery_pct=82.0,
        storage_pct=80.0,
        last_heartbeat_at=t0 + timedelta(hours=2),
    )
    rows = [
        Telemetry(
            node_id="CAM-01",
            ts=t0,
            gateway_received_at=t0,
            battery_pct=86.0,
            storage_pct=60.0,
            lat=7.25,
            lng=80.59,
            photo_count=5,
        ),
        Telemetry(
            node_id="CAM-01",
            ts=t0 + timedelta(hours=2),
            gateway_received_at=t0 + timedelta(hours=2),
            battery_pct=82.0,
            storage_pct=80.0,
            lat=7.25,
            lng=80.59,
            photo_count=20,
        ),
    ]
    plan = compute_node_plan(node, rows)
    # Storage growth: (80 - 60) / 2h = 10 %/h; remaining 20% -> 2.0h ETA
    assert plan.storage_growth_pct_per_hour == pytest.approx(10.0)
    assert plan.estimated_hours_until_full == pytest.approx(2.0)
    assert plan.capture_rate_per_hour == pytest.approx(10.0)
    assert plan.priority_score > 70.0

    # Ranger marks retrieval done -> priority immediately resets to 0.0
    node.retrieval_reset_at = t0 + timedelta(hours=2, minutes=5)
    reset_plan = compute_node_plan(node, rows)
    assert reset_plan.priority_score == 0.0
    assert reset_plan.effective_storage_pct == 0.0


def test_command_registry_extensibility_and_validation() -> None:
    reg = CommandRegistry()
    names = {spec["name"] for spec in reg.list_specs()}
    assert {"PERMA_SLEEP", "SHUTDOWN", "SET_HEARTBEAT", "QUERY_STATUS"} <= names

    spec, clean = reg.validate("SET_HEARTBEAT", {"interval_sec": 900})
    assert spec.code == CommandCode.SET_HEARTBEAT
    assert clean == {"interval_sec": 900}

    with pytest.raises(HTTPException) as exc:
        reg.validate("SET_HEARTBEAT", {"interval_sec": 5})
    assert exc.value.status_code == 422

    # Register an extension command dynamically (FR-CMD-02)
    reg.register(
        "CALIBRATE_RTC",
        CommandCode.EXT_CUSTOM,
        "Sync node clock",
        lambda p: {"offset_ms": int(p["offset_ms"])},
    )
    ext_spec, ext_params = reg.validate("CALIBRATE_RTC", {"offset_ms": 15})
    assert ext_spec.code == CommandCode.EXT_CUSTOM
    assert ext_params == {"offset_ms": 15}
