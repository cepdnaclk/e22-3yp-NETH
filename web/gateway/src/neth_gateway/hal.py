"""LoRa radio Hardware Abstraction Layer (FR-GW-01, FR-GW-04..06)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
import random
import struct
import time
from typing import Any, Protocol

import serial

from neth_proto import (
    ClimateReading,
    CommandAckPacket,
    CommandCode,
    DetectionPacket,
    HeartbeatPacket,
    decode_downlink_command,
    encode_command_ack,
    encode_detection,
    encode_heartbeat,
)

SLIP_END = 0xC0
SLIP_ESC = 0xDB
SLIP_ESC_END = 0xDC
SLIP_ESC_ESC = 0xDD


def encode_slip(payload: bytes) -> bytes:
    out = bytearray([SLIP_END])
    for b in payload:
        if b == SLIP_END:
            out.extend((SLIP_ESC, SLIP_ESC_END))
        elif b == SLIP_ESC:
            out.extend((SLIP_ESC, SLIP_ESC_ESC))
        else:
            out.append(b)
    out.append(SLIP_END)
    return bytes(out)


def decode_slip_frames(buffer: bytearray) -> list[bytes]:
    """Extract complete SLIP frames from mutable stream buffer in-place."""
    frames: list[bytes] = []
    while True:
        try:
            end_idx = buffer.index(SLIP_END)
        except ValueError:
            break
        raw_frame = bytes(buffer[:end_idx])
        del buffer[: end_idx + 1]
        if not raw_frame:
            continue
        decoded = bytearray()
        escaped = False
        corrupt = False
        for b in raw_frame:
            if escaped:
                if b == SLIP_ESC_END:
                    decoded.append(SLIP_END)
                elif b == SLIP_ESC_ESC:
                    decoded.append(SLIP_ESC)
                else:
                    corrupt = True
                    break
                escaped = False
            elif b == SLIP_ESC:
                escaped = True
            else:
                decoded.append(b)
        if not corrupt and not escaped and decoded:
            frames.append(bytes(decoded))
    return frames


@dataclass(frozen=True, slots=True)
class RadioFrame:
    raw: bytes
    rssi_dbm: float
    snr_db: float
    spreading_factor: int
    band_mhz: float
    received_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class RadioTransport(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def receive(self) -> AsyncIterator[RadioFrame]: ...
    async def transmit(self, node_id: str, frame: bytes) -> bool: ...
    def get_radio_metrics(self) -> dict[str, float | int]: ...


class SerialLoRaTransport:
    """UART/USB serial transport speaking SLIP over an ESP32 LoRa bridge."""

    def __init__(
        self,
        port: str,
        baudrate: int = 115200,
        band_mhz: float = 923.0,
        spreading_factor: int = 9,
        serial_factory: Any = None,
    ) -> None:
        self._port = port
        self._baudrate = baudrate
        self._band_mhz = band_mhz
        self._spreading_factor = spreading_factor
        self._serial_factory = serial_factory or serial.Serial
        self._ser: Any = None
        self._running = False
        self._last_rssi_dbm = -85.0
        self._last_snr_db = 7.5
        self._rx_frames = 0
        self._tx_frames = 0

    async def start(self) -> None:
        self._ser = await asyncio.to_thread(
            self._serial_factory, self._port, self._baudrate, timeout=0.1
        )
        self._running = True

    async def stop(self) -> None:
        self._running = False
        if self._ser is not None:
            with suppress(Exception):
                await asyncio.to_thread(self._ser.close)
            self._ser = None

    async def receive(self) -> AsyncIterator[RadioFrame]:
        rx_buf = bytearray()
        while self._running and self._ser is not None:
            chunk = await asyncio.to_thread(self._ser.read, 256)
            if not chunk:
                await asyncio.sleep(0.02)
                continue
            rx_buf.extend(chunk)
            if len(rx_buf) > 8192:
                # Guard memory against runaway noise on UART line
                rx_buf.clear()
                continue
            for frame in decode_slip_frames(rx_buf):
                # Optional 2-byte RSSI/SNR trailer protocol: [0xFE, rssi_i8, snr_i8, ...payload]
                rssi = self._last_rssi_dbm
                snr = self._last_snr_db
                payload = frame
                if len(frame) > 4 and frame[0] == 0xFE:
                    rssi_raw, snr_raw = struct.unpack(">bb", frame[1:3])
                    rssi = float(rssi_raw)
                    snr = float(snr_raw) / 4.0
                    payload = frame[3:]
                    self._last_rssi_dbm = rssi
                    self._last_snr_db = snr
                self._rx_frames += 1
                yield RadioFrame(
                    raw=payload,
                    rssi_dbm=rssi,
                    snr_db=snr,
                    spreading_factor=self._spreading_factor,
                    band_mhz=self._band_mhz,
                )

    async def transmit(self, node_id: str, frame: bytes) -> bool:
        if not self._running or self._ser is None:
            return False
        slip_data = encode_slip(frame)
        await asyncio.to_thread(self._ser.write, slip_data)
        self._tx_frames += 1
        return True

    def get_radio_metrics(self) -> dict[str, float | int]:
        return {
            "rssi_dbm": self._last_rssi_dbm,
            "snr_db": self._last_snr_db,
            "spreading_factor": self._spreading_factor,
            "band_mhz": self._band_mhz,
            "rx_frames": self._rx_frames,
            "tx_frames": self._tx_frames,
        }


@dataclass
class _SimNodeState:
    node_id: str
    lat: float
    lng: float
    battery_pct: int
    storage_pct: int
    hops: int
    seq: int = 1
    photo_count: int = 0
    heartbeat_sec: int = 900
    sleeping: bool = False


class SimulatedMeshTransport:
    """Multi-hop LoRa mesh simulator for local dev, load, and system verification."""

    SPECIES = ("elephas_maximus", "panthera_pardus", "axis_axis", "melursus_ursinus")

    def __init__(
        self,
        fleet_secret: bytes,
        node_count: int = 10,
        interval_sec: float = 2.0,
        band_mhz: float = 923.0,
        spreading_factor: int = 9,
        auto_generate: bool = True,
        seed: int = 22,
    ) -> None:
        self._fleet_secret = fleet_secret
        self._interval_sec = interval_sec
        self._band_mhz = band_mhz
        self._spreading_factor = spreading_factor
        self._auto_generate = auto_generate
        self._rng = random.Random(seed)
        self._queue: asyncio.Queue[RadioFrame | None] = asyncio.Queue()
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._last_rssi_dbm = -88.0
        self._last_snr_db = 6.5
        self._rx_frames = 0
        self._tx_frames = 0
        self.transmitted_frames: list[tuple[str, bytes]] = []

        self.nodes: dict[str, _SimNodeState] = {}
        for idx in range(1, node_count + 1):
            nid = f"CAM-{idx:03d}"
            self.nodes[nid] = _SimNodeState(
                node_id=nid,
                lat=round(6.4200 + (idx % 10) * 0.012, 6),
                lng=round(80.8800 + (idx // 10) * 0.015, 6),
                battery_pct=max(35, 98 - (idx * 3) % 55),
                storage_pct=(idx * 7) % 80,
                hops=idx % 4,
            )

    async def start(self) -> None:
        self._running = True
        if self._auto_generate:
            self._task = asyncio.create_task(self._emit_loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self._queue.put(None)

    async def _emit_loop(self) -> None:
        tick = 0
        while self._running:
            now_rtc = int(time.time())
            for node in list(self.nodes.values()):
                if node.sleeping:
                    continue
                node.seq = (node.seq + 1) & 0xFFFF
                node.photo_count += self._rng.randint(0, 3)
                node.storage_pct = min(100, node.storage_pct + (1 if tick % 3 == 0 else 0))
                hb = HeartbeatPacket(
                    nid=node.node_id,
                    rtc=now_rtc,
                    batt=node.battery_pct,
                    lat=node.lat,
                    lng=node.lng,
                    sto=node.storage_pct,
                    pcnt=node.photo_count,
                    bme280=ClimateReading(
                        temp_c=round(25.0 + self._rng.uniform(-2.0, 6.0), 2),
                        humidity_pct=round(70.0 + self._rng.uniform(-10.0, 20.0), 2),
                        pressure_hpa=round(1009.0 + self._rng.uniform(-4.0, 4.0), 1),
                    ),
                    seq=node.seq,
                    hops=node.hops,
                )
                raw = encode_heartbeat(hb, self._fleet_secret)
                await self.inject_raw(raw, rssi_dbm=-82.0 - node.hops * 6.0, snr_db=8.5 - node.hops * 2.0)

                if tick % 2 == 0 and self._rng.random() < 0.35:
                    node.seq = (node.seq + 1) & 0xFFFF
                    det = DetectionPacket(
                        nid=node.node_id,
                        rtc=now_rtc + 1,
                        label=self._rng.choice(self.SPECIES),
                        conf=round(self._rng.uniform(0.76, 0.98), 4),
                        batt=node.battery_pct,
                        lat=node.lat,
                        lng=node.lng,
                        seq=node.seq,
                        hops=node.hops,
                    )
                    await self.inject_raw(
                        encode_detection(det, self._fleet_secret),
                        rssi_dbm=-84.0 - node.hops * 6.0,
                        snr_db=7.5 - node.hops * 2.0,
                    )
            tick += 1
            await asyncio.sleep(self._interval_sec)

    async def inject_raw(
        self, raw: bytes, rssi_dbm: float = -86.0, snr_db: float = 6.0
    ) -> None:
        self._last_rssi_dbm = rssi_dbm
        self._last_snr_db = snr_db
        self._rx_frames += 1
        await self._queue.put(
            RadioFrame(
                raw=raw,
                rssi_dbm=rssi_dbm,
                snr_db=snr_db,
                spreading_factor=self._spreading_factor,
                band_mhz=self._band_mhz,
            )
        )

    async def receive(self) -> AsyncIterator[RadioFrame]:
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item

    async def transmit(self, node_id: str, frame: bytes) -> bool:
        self._tx_frames += 1
        self.transmitted_frames.append((node_id, frame))
        # Verify signed downlink and emit realistic multi-hop ACK if node exists in sim
        try:
            cmd = decode_downlink_command(frame, self._fleet_secret)
        except Exception:
            return False

        node = self.nodes.get(node_id)
        hops = node.hops if node is not None else 1
        if node is not None:
            if cmd.cmd_code == CommandCode.PERMA_SLEEP or cmd.cmd_code == CommandCode.SHUTDOWN:
                node.sleeping = True
            elif cmd.cmd_code == CommandCode.SET_HEARTBEAT and len(cmd.param_bytes) == 2:
                (interval,) = struct.unpack(">H", cmd.param_bytes)
                node.heartbeat_sec = interval
            node.seq = (node.seq + 1) & 0xFFFF
            seq = node.seq
        else:
            seq = 1

        ack = CommandAckPacket(
            nid=cmd.nid,
            cmd_seq=cmd.cmd_seq,
            rtc=int(time.time()),
            status_code=1,
            hops=hops,
            seq=seq,
        )
        await self.inject_raw(encode_command_ack(ack, self._fleet_secret))
        return True

    def get_radio_metrics(self) -> dict[str, float | int]:
        return {
            "rssi_dbm": self._last_rssi_dbm,
            "snr_db": self._last_snr_db,
            "spreading_factor": self._spreading_factor,
            "band_mhz": self._band_mhz,
            "rx_frames": self._rx_frames,
            "tx_frames": self._tx_frames,
        }
