"""Adversarial security tests for LoRa packet validation, MIC, and anti-replay."""

import json
import math
import struct

import pytest

from neth_proto import (
    ClimateReading,
    DetectionPacket,
    HeartbeatPacket,
    MAX_LORA_PAYLOAD_BYTES,
    ProtocolValidationError,
    ReplayWindow,
    compute_mic,
    decode_uplink,
    derive_node_key,
    encode_detection,
    encode_heartbeat,
)
from tests.conftest import FLEET_SECRET


pytestmark = pytest.mark.security


def test_bitflip_at_every_byte_offset_rejected() -> None:
    pkt = HeartbeatPacket(
        nid="CAM-01",
        rtc=1_794_320_000,
        batt=80,
        lat=7.25,
        lng=80.59,
        sto=30,
        pcnt=10,
        bme280=ClimateReading(26.0, 75.0, 1010.0),
        seq=1,
        hops=1,
    )
    valid = encode_heartbeat(pkt, FLEET_SECRET)
    for idx in range(len(valid)):
        for mask in (0x01, 0x80):
            tampered = bytearray(valid)
            tampered[idx] ^= mask
            with pytest.raises(ProtocolValidationError):
                decode_uplink(bytes(tampered), FLEET_SECRET)


def test_cross_node_key_spoofing_rejected() -> None:
    pkt = DetectionPacket(
        nid="CAM-A",
        rtc=1_794_320_000,
        label="leopard",
        conf=0.95,
        seq=1,
    )
    frame = bytearray(encode_heartbeat(
        HeartbeatPacket("CAM-A", 1_794_320_000, 90, 7.0, 80.0, 20, 1),
        FLEET_SECRET,
    ))
    spoof_key = derive_node_key(FLEET_SECRET, "CAM-B")
    frame[-4:] = compute_mic(spoof_key, bytes(frame[:-4]))
    with pytest.raises(ProtocolValidationError, match="MIC"):
        decode_uplink(bytes(frame), FLEET_SECRET)

    det_frame = bytearray(encode_detection(pkt, FLEET_SECRET))
    det_frame[-4:] = compute_mic(spoof_key, bytes(det_frame[:-4]))
    with pytest.raises(ProtocolValidationError, match="MIC"):
        decode_uplink(bytes(det_frame), FLEET_SECRET)


def test_replay_attack_rejected_and_forged_packet_does_not_poison_window() -> None:
    rw = ReplayWindow()
    pkt1 = encode_detection(
        DetectionPacket("CAM-1", 1_794_320_010, "elephant", 0.9, seq=10), FLEET_SECRET
    )
    pkt2 = encode_detection(
        DetectionPacket("CAM-1", 1_794_320_020, "elephant", 0.91, seq=11), FLEET_SECRET
    )

    assert decode_uplink(pkt1, FLEET_SECRET, replay_window=rw).seq == 10
    # Exact replay fails
    with pytest.raises(ProtocolValidationError, match="Replay"):
        decode_uplink(pkt1, FLEET_SECRET, replay_window=rw)

    # Attacker sends forged seq=11 with bad MIC; must NOT block legitimate seq=11
    forged = bytearray(pkt2)
    forged[-1] ^= 0xFF
    with pytest.raises(ProtocolValidationError, match="MIC"):
        decode_uplink(bytes(forged), FLEET_SECRET, replay_window=rw)

    assert decode_uplink(pkt2, FLEET_SECRET, replay_window=rw).seq == 11


@pytest.mark.parametrize("length", [0, 1, 10, 20, 60, 64, 256])
def test_invalid_frame_lengths_rejected(length: int) -> None:
    raw = b"\x4e" * length
    with pytest.raises(ProtocolValidationError):
        decode_uplink(raw, FLEET_SECRET)


def test_oversized_lora_payload_rejected_before_and_after_decode() -> None:
    with pytest.raises(ProtocolValidationError):
        encode_detection(
            DetectionPacket(
                nid="CAM-1",
                rtc=1_794_320_000,
                label="x" * 25,  # > 20 bytes
                conf=0.9,
            ),
            FLEET_SECRET,
        )

    # Craft a 60-byte binary frame even with valid MIC to ensure decode enforces <60B
    header = struct.pack(">BBB8sHI", 0x4E, (2 << 5), 0, b"CAM-1\x00\x00\x00", 1, 1000)
    body = b"\x00" * (MAX_LORA_PAYLOAD_BYTES - len(header) - 4)
    key = derive_node_key(FLEET_SECRET, "CAM-1")
    frame = header + body + compute_mic(key, header + body)
    assert len(frame) == 60
    with pytest.raises(ProtocolValidationError, match="60B"):
        decode_uplink(frame, FLEET_SECRET)


def test_coordinate_nan_bounds_and_node_id_null_injection_rejected() -> None:
    for bad_lat in (95.0, -91.0, math.nan, math.inf):
        with pytest.raises(ProtocolValidationError):
            encode_heartbeat(
                HeartbeatPacket("CAM-1", 1000, 50, bad_lat, 80.0, 10, 1), FLEET_SECRET
            )

    for bad_nid in ("N1\x00EVIL", "../etc", "TOOLONG99", "", "bad node"):
        with pytest.raises((ProtocolValidationError, ValueError)):
            encode_heartbeat(
                HeartbeatPacket(bad_nid, 1000, 50, 7.0, 80.0, 10, 1), FLEET_SECRET
            )

    # Raw binary embedded null-byte in node_id
    raw_nid = b"N1\x00X\x00\x00\x00\x00"
    header = struct.pack(">BBB8sHI", 0x4E, (1 << 5), 0, raw_nid, 1, 1000)
    body = struct.pack(">BBiiH", 50, 10, 7_000_000, 80_000_000, 1)
    with pytest.raises(ProtocolValidationError):
        decode_uplink(header + body + b"\x00\x00\x00\x00", FLEET_SECRET)


def test_json_malformed_and_control_char_labels_rejected() -> None:
    bad_json = json.dumps(
        {
            "nid": "DEV-1",
            "type": "DETECTION_EVENT",
            "rtc": 1000,
            "label": "leopard\n<script>",
            "conf": 0.9,
        }
    ).encode("utf-8")
    with pytest.raises(ProtocolValidationError, match="control"):
        decode_uplink(bad_json, FLEET_SECRET, allow_unsigned_json=True)
