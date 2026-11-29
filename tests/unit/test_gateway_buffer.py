"""Unit tests for gateway SQLite WAL OfflineBuffer and LoRa HAL."""

import asyncio
from pathlib import Path
import struct

import pytest

from neth_gateway.buffer import OfflineBuffer
from neth_gateway.hal import (
    SerialLoRaTransport,
    SimulatedMeshTransport,
    decode_slip_frames,
    encode_slip,
)
from neth_proto import (
    CommandAckPacket,
    CommandCode,
    DownlinkCommandPacket,
    decode_uplink,
    encode_downlink_command,
)
from tests.conftest import FLEET_SECRET


pytestmark = pytest.mark.unit


def test_offline_buffer_fifo_wal_persistence_and_overflow(tmp_path: Path) -> None:
    db_file = tmp_path / "gw_buf.db"
    buf = OfflineBuffer(db_file, max_entries=3)
    try:
        for i in range(4):
            buf.enqueue_uplink(
                topic="neth/v1/uplink/GW-01",
                payload={"seq": i, "nid": "CAM-1"},
                device_rtc=1_794_320_000 + i,
                gateway_received_at=f"2026-11-29T10:00:0{i}Z",
            )
        # Oldest item (seq=0) evicted when max_entries=3 hit
        assert buf.uplink_depth() == 3
        assert buf.overflow_evicted_count == 1
    finally:
        buf.close()

    # Reopen from disk to prove durability across process restarts
    reopened = OfflineBuffer(db_file, max_entries=3)
    try:
        batch = reopened.peek_uplink_batch(limit=10)
        assert [item.payload["seq"] for item in batch] == [1, 2, 3]
        assert [item.device_rtc for item in batch] == [
            1_794_320_001,
            1_794_320_002,
            1_794_320_003,
        ]
        deleted = reopened.ack_uplink_ids([batch[0].id, batch[1].id])
        assert deleted == 2
        assert reopened.uplink_depth() == 1
        reopened.enqueue_image("/tmp/img1.jpg", "abc123", "CAM-1", "2026-11-29T10:00:00Z")
        assert reopened.image_depth() == 1
        assert reopened.depth() == 2
    finally:
        reopened.close()


def test_slip_frame_roundtrip_and_split_reads() -> None:
    payload = b"\x4e\xc0\xdb\x01\x02\x03"
    encoded = encode_slip(payload)
    buf = bytearray(encoded[:4])
    assert decode_slip_frames(buf) == []
    buf.extend(encoded[4:])
    assert decode_slip_frames(buf) == [payload]


async def test_serial_lora_transport_parses_rssi_snr_trailer() -> None:
    rx_stream = bytearray(encode_slip(b"\xFE" + struct.pack(">bb", -92, 24) + b"HELLO"))
    written: list[bytes] = []

    class FakeSerial:
        def __init__(self, *args, **kwargs) -> None:
            self.closed = False

        def read(self, n: int) -> bytes:
            if not rx_stream:
                return b""
            out = bytes(rx_stream[:n])
            del rx_stream[:n]
            return out

        def write(self, data: bytes) -> int:
            written.append(data)
            return len(data)

        def close(self) -> None:
            self.closed = True

    transport = SerialLoRaTransport("COM99", serial_factory=FakeSerial)
    await transport.start()
    frames = []
    async for f in transport.receive():
        frames.append(f)
        break
    assert len(frames) == 1
    assert frames[0].raw == b"HELLO"
    assert frames[0].rssi_dbm == pytest.approx(-92.0)
    assert frames[0].snr_db == pytest.approx(6.0)
    assert await transport.transmit("CAM-1", b"PING") is True
    assert written == [encode_slip(b"PING")]
    await transport.stop()


async def test_simulated_mesh_transport_downlink_emits_multihop_ack() -> None:
    sim = SimulatedMeshTransport(
        fleet_secret=FLEET_SECRET,
        node_count=3,
        auto_generate=False,
    )
    await sim.start()
    cmd = DownlinkCommandPacket(
        nid="CAM-002",
        cmd_code=CommandCode.SET_HEARTBEAT,
        cmd_seq=44,
        rtc=1_794_320_500,
        param_bytes=struct.pack(">H", 600),
    )
    raw_cmd = encode_downlink_command(cmd, FLEET_SECRET)
    ok = await sim.transmit("CAM-002", raw_cmd)
    assert ok is True

    ack_frame = None
    async for frame in sim.receive():
        ack_frame = frame
        break

    await sim.stop()
    assert ack_frame is not None
    decoded = decode_uplink(ack_frame.raw, FLEET_SECRET)
    assert isinstance(decoded, CommandAckPacket)
    assert decoded.cmd_seq == 44
    assert decoded.status_code == 1
    assert decoded.hops == 2
    assert sim.nodes["CAM-002"].heartbeat_sec == 600
