"""Unit tests for neth_proto binary & JSON wire contract (FR-NOD-01..07)."""

import json
import struct

import pytest

from neth_proto import (
    ClimateReading,
    CommandAckPacket,
    CommandCode,
    DetectionPacket,
    DownlinkCommandPacket,
    HeartbeatPacket,
    MAX_LORA_PAYLOAD_BYTES,
    ProtocolValidationError,
    ReplayWindow,
    decode_downlink_command,
    decode_uplink,
    derive_node_key,
    encode_command_ack,
    encode_detection,
    encode_downlink_command,
    encode_heartbeat,
)
from tests.conftest import FLEET_SECRET


pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "bme",
    [
        ClimateReading(temp_c=24.35, humidity_pct=78.5, pressure_hpa=1012.4),
        ClimateReading(temp_c=-5.25, humidity_pct=None, pressure_hpa=None),
        ClimateReading(temp_c=None, humidity_pct=61.2, pressure_hpa=998.1),
        ClimateReading(temp_c=None, humidity_pct=None, pressure_hpa=1005.0),
        ClimateReading(),  # FR-NOD-07: missing climate accepted
    ],
)
def test_heartbeat_roundtrip_and_partial_climate(bme: ClimateReading) -> None:
    pkt = HeartbeatPacket(
        nid="CAM-01",
        rtc=1_794_320_000,
        batt=87,
        lat=7.254912,
        lng=80.597412,
        sto=42,
        pcnt=19,
        bme280=bme,
        seq=12,
        hops=2,
    )
    frame = encode_heartbeat(pkt, FLEET_SECRET)
    assert len(frame) < MAX_LORA_PAYLOAD_BYTES  # FR-NOD-06: strictly < 60B

    decoded = decode_uplink(frame, FLEET_SECRET)
    assert isinstance(decoded, HeartbeatPacket)
    assert decoded.nid == "CAM-01"
    assert decoded.rtc == 1_794_320_000
    assert decoded.batt == 87
    assert decoded.sto == 42
    assert decoded.pcnt == 19
    assert decoded.seq == 12
    assert decoded.hops == 2
    assert decoded.lat == pytest.approx(7.254912, abs=1e-6)
    assert decoded.lng == pytest.approx(80.597412, abs=1e-6)
    assert decoded.bme280.temp_c == (
        pytest.approx(bme.temp_c, abs=0.01) if bme.temp_c is not None else None
    )
    assert decoded.bme280.humidity_pct == (
        pytest.approx(bme.humidity_pct, abs=0.01)
        if bme.humidity_pct is not None
        else None
    )
    assert decoded.bme280.pressure_hpa == (
        pytest.approx(bme.pressure_hpa, abs=0.1)
        if bme.pressure_hpa is not None
        else None
    )


def test_detection_roundtrip_minimal_and_with_telemetry() -> None:
    minimal = DetectionPacket(
        nid="CAM-02",
        rtc=1_794_320_111,
        label="elephas_maximus",
        conf=0.9432,
        seq=5,
        hops=1,
    )
    frame_min = encode_detection(minimal, FLEET_SECRET)
    assert len(frame_min) < MAX_LORA_PAYLOAD_BYTES

    dec_min = decode_uplink(frame_min, FLEET_SECRET)
    assert isinstance(dec_min, DetectionPacket)
    assert dec_min.label == "elephas_maximus"
    assert dec_min.conf == pytest.approx(0.9432, abs=1e-4)
    assert dec_min.batt is None
    assert dec_min.lat is None

    enriched = DetectionPacket(
        nid="CAM-02",
        rtc=1_794_320_222,
        label="panthera_pardus_koti",  # exact 20 bytes
        conf=0.8811,
        batt=64,
        lat=6.425001,
        lng=81.482001,
        seq=6,
        hops=3,
    )
    frame_full = encode_detection(enriched, FLEET_SECRET)
    assert len(frame_full) < MAX_LORA_PAYLOAD_BYTES  # 54 bytes < 60

    dec_full = decode_uplink(frame_full, FLEET_SECRET)
    assert isinstance(dec_full, DetectionPacket)
    assert dec_full.label == "panthera_pardus_koti"
    assert dec_full.batt == 64
    assert dec_full.sto is None
    assert dec_full.lat == pytest.approx(6.425001, abs=1e-6)
    assert dec_full.lng == pytest.approx(81.482001, abs=1e-6)


def test_downlink_command_and_ack_roundtrip() -> None:
    cmd = DownlinkCommandPacket(
        nid="CAM-09",
        cmd_code=CommandCode.SET_HEARTBEAT,
        cmd_seq=301,
        rtc=1_794_321_000,
        param_bytes=struct.pack(">H", 900),
        hops=0,
    )
    raw_cmd = encode_downlink_command(cmd, FLEET_SECRET)
    assert len(raw_cmd) < MAX_LORA_PAYLOAD_BYTES
    dec_cmd = decode_downlink_command(raw_cmd, FLEET_SECRET)
    assert dec_cmd == cmd

    ack = CommandAckPacket(
        nid="CAM-09",
        cmd_seq=301,
        rtc=1_794_321_004,
        status_code=1,
        hops=2,
        seq=99,
    )
    raw_ack = encode_command_ack(ack, FLEET_SECRET)
    assert len(raw_ack) < MAX_LORA_PAYLOAD_BYTES
    dec_ack = decode_uplink(raw_ack, FLEET_SECRET)
    assert dec_ack == ack


def test_json_dev_mode_gating_and_partial_bme() -> None:
    payload = json.dumps(
        {
            "nid": "DEV-1",
            "type": "TELEMETRY_HEARTBEAT",
            "rtc": 1_794_322_000,
            "batt": 91,
            "lat": 7.1,
            "lng": 80.6,
            "sto": 15,
            "pcnt": 3,
            "bme280": {"temp_c": 27.1},
        }
    ).encode("utf-8")

    with pytest.raises(ProtocolValidationError):
        decode_uplink(payload, FLEET_SECRET, allow_unsigned_json=False)

    pkt = decode_uplink(payload, FLEET_SECRET, allow_unsigned_json=True)
    assert isinstance(pkt, HeartbeatPacket)
    assert pkt.bme280.temp_c == pytest.approx(27.1)
    assert pkt.bme280.humidity_pct is None
    assert pkt.bme280.pressure_hpa is None


def test_replay_window_wraparound_and_out_of_order() -> None:
    rw = ReplayWindow(window_size=8)
    assert rw.check_and_update("N1", seq=65534, rtc=1000) is True
    assert rw.check_and_update("N1", seq=65535, rtc=1010) is True
    assert rw.check_and_update("N1", seq=1, rtc=1020) is True
    # Delayed packet seq=0 arriving via multi-hop path within window
    assert rw.check_and_update("N1", seq=0, rtc=1015) is True
    # Duplicate seq=0 now rejected
    assert rw.check_and_update("N1", seq=0, rtc=1015) is False
    # Separate node key derivation differs
    assert derive_node_key(FLEET_SECRET, "N1") != derive_node_key(FLEET_SECRET, "N2")
