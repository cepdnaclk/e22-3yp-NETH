"""Compact (<60-byte) LoRa binary wire codec and JSON simulator validator."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import struct
from typing import Any

from .constants import (
    COMMAND_CODE_TO_NAME,
    CommandCode,
    FLAG_HAS_HUM,
    FLAG_HAS_PRESS,
    FLAG_HAS_TELEM,
    FLAG_HAS_TEMP,
    FLAG_RELAYED,
    HEADER_FORMAT,
    HEADER_SIZE,
    MAGIC_BYTE,
    MAX_CMD_PARAM_BYTES,
    MAX_HOPS,
    MAX_LABEL_BYTES,
    MAX_LORA_PAYLOAD_BYTES,
    MIC_SIZE,
    NAME_TO_PACKET_TYPE,
    NODE_ID_RE,
    PACKET_TYPE_NAMES,
    PacketType,
    VALID_FLAGS_MASK,
)
from .crypto import ReplayWindow, compute_mic, derive_node_key, verify_mic


class ProtocolValidationError(ValueError):
    """Raised when an uplink or downlink packet violates the NETH contract."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ClimateReading:
    temp_c: float | None = None
    humidity_pct: float | None = None
    pressure_hpa: float | None = None


@dataclass(frozen=True, slots=True)
class HeartbeatPacket:
    nid: str
    rtc: int
    batt: int
    lat: float
    lng: float
    sto: int
    pcnt: int
    bme280: ClimateReading = field(default_factory=ClimateReading)
    seq: int = 0
    hops: int = 0
    type: str = "TELEMETRY_HEARTBEAT"

    def to_dict(self) -> dict[str, Any]:
        bme: dict[str, float] = {}
        if self.bme280.temp_c is not None:
            bme["temp_c"] = self.bme280.temp_c
        if self.bme280.humidity_pct is not None:
            bme["humidity_pct"] = self.bme280.humidity_pct
        if self.bme280.pressure_hpa is not None:
            bme["pressure_hpa"] = self.bme280.pressure_hpa
        return {
            "nid": self.nid,
            "type": self.type,
            "rtc": self.rtc,
            "batt": self.batt,
            "lat": self.lat,
            "lng": self.lng,
            "sto": self.sto,
            "pcnt": self.pcnt,
            "bme280": bme,
            "seq": self.seq,
            "hops": self.hops,
        }


@dataclass(frozen=True, slots=True)
class DetectionPacket:
    nid: str
    rtc: int
    label: str
    conf: float
    batt: int | None = None
    lat: float | None = None
    lng: float | None = None
    sto: int | None = None
    seq: int = 0
    hops: int = 0
    type: str = "DETECTION_EVENT"

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "nid": self.nid,
            "type": self.type,
            "rtc": self.rtc,
            "label": self.label,
            "conf": self.conf,
            "seq": self.seq,
            "hops": self.hops,
        }
        if self.batt is not None:
            payload["batt"] = self.batt
        if self.sto is not None:
            payload["sto"] = self.sto
        if self.lat is not None and self.lng is not None:
            payload["lat"] = self.lat
            payload["lng"] = self.lng
        return payload


@dataclass(frozen=True, slots=True)
class DownlinkCommandPacket:
    nid: str
    cmd_code: CommandCode
    cmd_seq: int
    rtc: int
    param_bytes: bytes = b""
    hops: int = 0
    type: str = "DOWNLINK_CMD"

    def to_dict(self) -> dict[str, Any]:
        return {
            "nid": self.nid,
            "type": self.type,
            "cmd_code": int(self.cmd_code),
            "cmd_name": COMMAND_CODE_TO_NAME.get(int(self.cmd_code), "EXT_CUSTOM"),
            "cmd_seq": self.cmd_seq,
            "rtc": self.rtc,
            "param_hex": self.param_bytes.hex(),
            "hops": self.hops,
        }


@dataclass(frozen=True, slots=True)
class CommandAckPacket:
    nid: str
    cmd_seq: int
    rtc: int
    status_code: int  # 1 = applied, 2 = failed
    hops: int = 0
    seq: int = 0
    type: str = "CMD_ACK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "nid": self.nid,
            "type": self.type,
            "cmd_seq": self.cmd_seq,
            "rtc": self.rtc,
            "status_code": self.status_code,
            "status": "applied" if self.status_code == 1 else "failed",
            "hops": self.hops,
            "seq": self.seq,
        }


UplinkPacket = HeartbeatPacket | DetectionPacket | CommandAckPacket


def _validate_node_id(nid: Any) -> str:
    if not isinstance(nid, str) or not NODE_ID_RE.match(nid):
        raise ProtocolValidationError(f"Invalid node identifier: {nid!r}")
    return nid


def _validate_int_range(val: Any, name: str, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or not (lo <= val <= hi):
        raise ProtocolValidationError(f"{name} out of range [{lo}, {hi}]: {val!r}")
    return val


def _validate_finite_float(val: Any, name: str, lo: float, hi: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ProtocolValidationError(f"{name} must be numeric: {val!r}")
    f = float(val)
    if not math.isfinite(f) or not (lo <= f <= hi):
        raise ProtocolValidationError(f"{name} out of range [{lo}, {hi}]: {val!r}")
    return f


def _validate_label(label: Any) -> str:
    if not isinstance(label, str):
        raise ProtocolValidationError("label must be a string")
    cleaned = label.strip()
    if not cleaned:
        raise ProtocolValidationError("label must not be empty")
    for ch in cleaned:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            raise ProtocolValidationError("label contains control characters")
    encoded = cleaned.encode("utf-8")
    if len(encoded) > MAX_LABEL_BYTES:
        raise ProtocolValidationError(
            f"label UTF-8 length {len(encoded)} exceeds {MAX_LABEL_BYTES} bytes"
        )
    return cleaned


def _encode_node_id(nid: str) -> bytes:
    _validate_node_id(nid)
    return nid.encode("ascii").ljust(8, b"\x00")


def _decode_node_id(raw_nid: bytes) -> str:
    trimmed = raw_nid.rstrip(b"\x00")
    if b"\x00" in trimmed:
        raise ProtocolValidationError("Embedded null byte in node_id")
    try:
        nid = trimmed.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ProtocolValidationError("Non-ASCII bytes in node_id") from exc
    return _validate_node_id(nid)


def _check_frame_size(frame: bytes) -> None:
    if len(frame) >= MAX_LORA_PAYLOAD_BYTES:
        raise ProtocolValidationError(
            f"Payload length {len(frame)} violates LoRa <{MAX_LORA_PAYLOAD_BYTES}B limit"
        )


def encode_heartbeat(packet: HeartbeatPacket, fleet_secret: bytes) -> bytes:
    """Encode a TELEMETRY_HEARTBEAT packet into <60 bytes with 4-byte HMAC MIC."""
    nid_bytes = _encode_node_id(packet.nid)
    hops = _validate_int_range(packet.hops, "hops", 0, MAX_HOPS)
    seq = _validate_int_range(packet.seq, "seq", 0, 0xFFFF)
    rtc = _validate_int_range(packet.rtc, "rtc", 0, 0xFFFFFFFF)
    batt = _validate_int_range(packet.batt, "batt", 0, 100)
    sto = _validate_int_range(packet.sto, "sto", 0, 100)
    lat = _validate_finite_float(packet.lat, "lat", -90.0, 90.0)
    lng = _validate_finite_float(packet.lng, "lng", -180.0, 180.0)
    pcnt = _validate_int_range(packet.pcnt, "pcnt", 0, 0xFFFF)

    flags = FLAG_RELAYED if hops > 0 else 0
    climate_chunks: list[bytes] = []
    if packet.bme280.temp_c is not None:
        temp = _validate_finite_float(packet.bme280.temp_c, "temp_c", -40.0, 85.0)
        flags |= FLAG_HAS_TEMP
        climate_chunks.append(struct.pack(">h", round(temp * 100)))
    if packet.bme280.humidity_pct is not None:
        hum = _validate_finite_float(
            packet.bme280.humidity_pct, "humidity_pct", 0.0, 100.0
        )
        flags |= FLAG_HAS_HUM
        climate_chunks.append(struct.pack(">H", round(hum * 100)))
    if packet.bme280.pressure_hpa is not None:
        press = _validate_finite_float(
            packet.bme280.pressure_hpa, "pressure_hpa", 0.0, 1200.0
        )
        flags |= FLAG_HAS_PRESS
        climate_chunks.append(struct.pack(">H", round(press * 10)))

    type_and_flags = (int(PacketType.TELEMETRY_HEARTBEAT) << 5) | flags
    header = struct.pack(
        HEADER_FORMAT, MAGIC_BYTE, type_and_flags, hops, nid_bytes, seq, rtc
    )
    body = struct.pack(
        ">BBiiH", batt, sto, round(lat * 1_000_000), round(lng * 1_000_000), pcnt
    )
    unsigned = header + body + b"".join(climate_chunks)
    key = derive_node_key(fleet_secret, packet.nid)
    frame = unsigned + compute_mic(key, unsigned)
    _check_frame_size(frame)
    return frame


def encode_detection(packet: DetectionPacket, fleet_secret: bytes) -> bytes:
    """Encode a DETECTION_EVENT packet into <60 bytes with 4-byte HMAC MIC."""
    nid_bytes = _encode_node_id(packet.nid)
    hops = _validate_int_range(packet.hops, "hops", 0, MAX_HOPS)
    seq = _validate_int_range(packet.seq, "seq", 0, 0xFFFF)
    rtc = _validate_int_range(packet.rtc, "rtc", 0, 0xFFFFFFFF)
    conf = _validate_finite_float(packet.conf, "conf", 0.0, 1.0)
    label = _validate_label(packet.label)
    label_bytes = label.encode("utf-8")

    flags = FLAG_RELAYED if hops > 0 else 0
    telem_chunk = b""
    has_any_telem = any(
        v is not None for v in (packet.batt, packet.lat, packet.lng, packet.sto)
    )
    if has_any_telem:
        if packet.batt is None or packet.lat is None or packet.lng is None:
            raise ProtocolValidationError(
                "Detection telemetry requires batt, lat, and lng together"
            )
        batt = _validate_int_range(packet.batt, "batt", 0, 100)
        sto_byte = (
            255
            if packet.sto is None
            else _validate_int_range(packet.sto, "sto", 0, 100)
        )
        lat = _validate_finite_float(packet.lat, "lat", -90.0, 90.0)
        lng = _validate_finite_float(packet.lng, "lng", -180.0, 180.0)
        flags |= FLAG_HAS_TELEM
        telem_chunk = struct.pack(
            ">BBii", batt, sto_byte, round(lat * 1_000_000), round(lng * 1_000_000)
        )

    type_and_flags = (int(PacketType.DETECTION_EVENT) << 5) | flags
    header = struct.pack(
        HEADER_FORMAT, MAGIC_BYTE, type_and_flags, hops, nid_bytes, seq, rtc
    )
    body = struct.pack(">HB", round(conf * 10_000), len(label_bytes)) + label_bytes
    unsigned = header + body + telem_chunk
    key = derive_node_key(fleet_secret, packet.nid)
    frame = unsigned + compute_mic(key, unsigned)
    _check_frame_size(frame)
    return frame


def encode_downlink_command(
    packet: DownlinkCommandPacket, fleet_secret: bytes
) -> bytes:
    """Encode a signed DOWNLINK_CMD packet into <60 bytes."""
    nid_bytes = _encode_node_id(packet.nid)
    hops = _validate_int_range(packet.hops, "hops", 0, MAX_HOPS)
    cmd_seq = _validate_int_range(packet.cmd_seq, "cmd_seq", 0, 0xFFFF)
    rtc = _validate_int_range(packet.rtc, "rtc", 0, 0xFFFFFFFF)
    cmd_code = int(packet.cmd_code)
    if cmd_code not in COMMAND_CODE_TO_NAME:
        raise ProtocolValidationError(f"Unsupported command code: {cmd_code}")
    if len(packet.param_bytes) > MAX_CMD_PARAM_BYTES:
        raise ProtocolValidationError(
            f"Command parameters exceed {MAX_CMD_PARAM_BYTES} bytes"
        )

    flags = FLAG_RELAYED if hops > 0 else 0
    type_and_flags = (int(PacketType.DOWNLINK_CMD) << 5) | flags
    header = struct.pack(
        HEADER_FORMAT, MAGIC_BYTE, type_and_flags, hops, nid_bytes, cmd_seq, rtc
    )
    body = struct.pack(">BB", cmd_code, len(packet.param_bytes)) + packet.param_bytes
    unsigned = header + body
    key = derive_node_key(fleet_secret, packet.nid)
    frame = unsigned + compute_mic(key, unsigned)
    _check_frame_size(frame)
    return frame


def decode_downlink_command(
    raw: bytes, fleet_secret: bytes
) -> DownlinkCommandPacket:
    """Decode and verify a signed DOWNLINK_CMD binary frame."""
    _check_frame_size(raw)
    if len(raw) < HEADER_SIZE + 2 + MIC_SIZE:
        raise ProtocolValidationError("Truncated downlink command frame")
    magic, type_and_flags, hops, raw_nid, cmd_seq, rtc = struct.unpack(
        HEADER_FORMAT, raw[:HEADER_SIZE]
    )
    if magic != MAGIC_BYTE:
        raise ProtocolValidationError("Invalid magic byte")
    pkt_type = (type_and_flags >> 5) & 0x07
    flags = type_and_flags & 0x1F
    if pkt_type != PacketType.DOWNLINK_CMD:
        raise ProtocolValidationError("Frame is not DOWNLINK_CMD")
    if flags & ~VALID_FLAGS_MASK:
        raise ProtocolValidationError("Unknown header flags")
    if hops > MAX_HOPS:
        raise ProtocolValidationError("Hop count out of bounds")
    nid = _decode_node_id(raw_nid)

    unsigned = raw[:-MIC_SIZE]
    mic = raw[-MIC_SIZE:]
    key = derive_node_key(fleet_secret, nid)
    if not verify_mic(key, unsigned, mic):
        raise ProtocolValidationError("Invalid MIC signature")

    body = unsigned[HEADER_SIZE:]
    if len(body) < 2:
        raise ProtocolValidationError("Missing command body")
    cmd_code_raw, param_len = struct.unpack(">BB", body[:2])
    if param_len > MAX_CMD_PARAM_BYTES or len(body) != 2 + param_len:
        raise ProtocolValidationError("Malformed command parameter length")
    if cmd_code_raw not in COMMAND_CODE_TO_NAME:
        raise ProtocolValidationError(f"Unknown command code {cmd_code_raw}")
    return DownlinkCommandPacket(
        nid=nid,
        cmd_code=CommandCode(cmd_code_raw),
        cmd_seq=cmd_seq,
        rtc=rtc,
        param_bytes=body[2:],
        hops=hops,
    )


def encode_command_ack(packet: CommandAckPacket, fleet_secret: bytes) -> bytes:
    """Encode a signed CMD_ACK uplink frame (<60 bytes)."""
    nid_bytes = _encode_node_id(packet.nid)
    hops = _validate_int_range(packet.hops, "hops", 0, MAX_HOPS)
    seq = _validate_int_range(packet.seq, "seq", 0, 0xFFFF)
    rtc = _validate_int_range(packet.rtc, "rtc", 0, 0xFFFFFFFF)
    cmd_seq = _validate_int_range(packet.cmd_seq, "cmd_seq", 0, 0xFFFF)
    status_code = _validate_int_range(packet.status_code, "status_code", 1, 2)

    flags = FLAG_RELAYED if hops > 0 else 0
    type_and_flags = (int(PacketType.CMD_ACK) << 5) | flags
    header = struct.pack(
        HEADER_FORMAT, MAGIC_BYTE, type_and_flags, hops, nid_bytes, seq, rtc
    )
    body = struct.pack(">HB", cmd_seq, status_code)
    unsigned = header + body
    key = derive_node_key(fleet_secret, packet.nid)
    frame = unsigned + compute_mic(key, unsigned)
    _check_frame_size(frame)
    return frame


def _decode_binary_uplink(
    raw: bytes,
    fleet_secret: bytes,
    replay_window: ReplayWindow | None,
) -> UplinkPacket:
    _check_frame_size(raw)
    if len(raw) < HEADER_SIZE + MIC_SIZE:
        raise ProtocolValidationError("Truncated LoRa frame")

    magic, type_and_flags, hops, raw_nid, seq, rtc = struct.unpack(
        HEADER_FORMAT, raw[:HEADER_SIZE]
    )
    if magic != MAGIC_BYTE:
        raise ProtocolValidationError(f"Invalid magic byte: {magic:#x}")
    if hops > MAX_HOPS:
        raise ProtocolValidationError(f"Hop count out of bounds: {hops}")

    pkt_type_val = (type_and_flags >> 5) & 0x07
    flags = type_and_flags & 0x1F
    if flags & ~VALID_FLAGS_MASK:
        raise ProtocolValidationError("Unknown header flags")

    try:
        pkt_type = PacketType(pkt_type_val)
    except ValueError as exc:
        raise ProtocolValidationError(f"Unsupported packet type: {pkt_type_val}") from exc

    if pkt_type == PacketType.DOWNLINK_CMD:
        raise ProtocolValidationError("DOWNLINK_CMD is not a valid uplink packet")

    nid = _decode_node_id(raw_nid)
    unsigned = raw[:-MIC_SIZE]
    mic = raw[-MIC_SIZE:]

    key = derive_node_key(fleet_secret, nid)
    if not verify_mic(key, unsigned, mic):
        raise ProtocolValidationError("Invalid MIC signature")

    body = unsigned[HEADER_SIZE:]

    if pkt_type == PacketType.TELEMETRY_HEARTBEAT:
        pkt = _parse_heartbeat_body(nid, seq, rtc, hops, flags, body)
    elif pkt_type == PacketType.DETECTION_EVENT:
        pkt = _parse_detection_body(nid, seq, rtc, hops, flags, body)
    else:
        pkt = _parse_cmd_ack_body(nid, seq, rtc, hops, body)

    if replay_window is not None and not replay_window.check_and_update(nid, seq, rtc):
        raise ProtocolValidationError(f"Replay or stale packet rejected for {nid}")

    return pkt


def _parse_heartbeat_body(
    nid: str, seq: int, rtc: int, hops: int, flags: int, body: bytes
) -> HeartbeatPacket:
    base_fmt = ">BBiiH"
    base_size = struct.calcsize(base_fmt)
    if len(body) < base_size:
        raise ProtocolValidationError("Truncated TELEMETRY_HEARTBEAT body")

    batt, sto, lat_e6, lng_e6, pcnt = struct.unpack(base_fmt, body[:base_size])
    offset = base_size

    batt = _validate_int_range(batt, "batt", 0, 100)
    sto = _validate_int_range(sto, "sto", 0, 100)
    lat = _validate_finite_float(lat_e6 / 1_000_000.0, "lat", -90.0, 90.0)
    lng = _validate_finite_float(lng_e6 / 1_000_000.0, "lng", -180.0, 180.0)

    temp_c: float | None = None
    humidity_pct: float | None = None
    pressure_hpa: float | None = None

    if flags & FLAG_HAS_TEMP:
        if len(body) < offset + 2:
            raise ProtocolValidationError("Truncated temperature field")
        (raw_temp,) = struct.unpack(">h", body[offset : offset + 2])
        temp_c = _validate_finite_float(raw_temp / 100.0, "temp_c", -40.0, 85.0)
        offset += 2

    if flags & FLAG_HAS_HUM:
        if len(body) < offset + 2:
            raise ProtocolValidationError("Truncated humidity field")
        (raw_hum,) = struct.unpack(">H", body[offset : offset + 2])
        humidity_pct = _validate_finite_float(
            raw_hum / 100.0, "humidity_pct", 0.0, 100.0
        )
        offset += 2

    if flags & FLAG_HAS_PRESS:
        if len(body) < offset + 2:
            raise ProtocolValidationError("Truncated pressure field")
        (raw_press,) = struct.unpack(">H", body[offset : offset + 2])
        pressure_hpa = _validate_finite_float(
            raw_press / 10.0, "pressure_hpa", 0.0, 1200.0
        )
        offset += 2

    if offset != len(body):
        raise ProtocolValidationError("Unexpected trailing bytes in heartbeat body")

    return HeartbeatPacket(
        nid=nid,
        rtc=rtc,
        batt=batt,
        lat=lat,
        lng=lng,
        sto=sto,
        pcnt=pcnt,
        bme280=ClimateReading(
            temp_c=temp_c, humidity_pct=humidity_pct, pressure_hpa=pressure_hpa
        ),
        seq=seq,
        hops=hops,
    )


def _parse_detection_body(
    nid: str, seq: int, rtc: int, hops: int, flags: int, body: bytes
) -> DetectionPacket:
    if len(body) < 3:
        raise ProtocolValidationError("Truncated DETECTION_EVENT body")
    conf_bp, label_len = struct.unpack(">HB", body[:3])
    if label_len < 1 or label_len > MAX_LABEL_BYTES:
        raise ProtocolValidationError(f"Invalid label length: {label_len}")
    offset = 3 + label_len
    if len(body) < offset:
        raise ProtocolValidationError("Truncated detection label")
    try:
        label_raw = body[3:offset].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ProtocolValidationError("Invalid UTF-8 in detection label") from exc
    label = _validate_label(label_raw)
    conf = _validate_finite_float(conf_bp / 10_000.0, "conf", 0.0, 1.0)

    batt: int | None = None
    sto: int | None = None
    lat: float | None = None
    lng: float | None = None

    if flags & FLAG_HAS_TELEM:
        if len(body) != offset + 10:
            raise ProtocolValidationError("Malformed detection telemetry extension")
        batt, sto_raw, lat_e6, lng_e6 = struct.unpack(">BBii", body[offset:])
        batt = _validate_int_range(batt, "batt", 0, 100)
        sto = None if sto_raw == 255 else _validate_int_range(sto_raw, "sto", 0, 100)
        lat = _validate_finite_float(lat_e6 / 1_000_000.0, "lat", -90.0, 90.0)
        lng = _validate_finite_float(lng_e6 / 1_000_000.0, "lng", -180.0, 180.0)
    elif offset != len(body):
        raise ProtocolValidationError("Unexpected trailing bytes in detection body")

    return DetectionPacket(
        nid=nid,
        rtc=rtc,
        label=label,
        conf=conf,
        batt=batt,
        lat=lat,
        lng=lng,
        sto=sto,
        seq=seq,
        hops=hops,
    )


def _parse_cmd_ack_body(
    nid: str, seq: int, rtc: int, hops: int, body: bytes
) -> CommandAckPacket:
    if len(body) != 3:
        raise ProtocolValidationError("Malformed CMD_ACK body length")
    cmd_seq, status_code = struct.unpack(">HB", body)
    status_code = _validate_int_range(status_code, "status_code", 1, 2)
    return CommandAckPacket(
        nid=nid, cmd_seq=cmd_seq, rtc=rtc, status_code=status_code, hops=hops, seq=seq
    )


def _decode_json_uplink(
    raw: bytes, replay_window: ReplayWindow | None
) -> UplinkPacket:
    if len(raw) > 512:
        raise ProtocolValidationError("Dev JSON payload exceeds 512-byte bound")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolValidationError("Malformed JSON payload") from exc
    if not isinstance(data, dict):
        raise ProtocolValidationError("JSON payload must be an object")

    nid = _validate_node_id(data.get("nid"))
    pkt_type_str = data.get("type")
    if not isinstance(pkt_type_str, str) or pkt_type_str not in NAME_TO_PACKET_TYPE:
        raise ProtocolValidationError(f"Unknown packet type: {pkt_type_str!r}")
    pkt_type = NAME_TO_PACKET_TYPE[pkt_type_str]
    rtc = _validate_int_range(data.get("rtc"), "rtc", 0, 0xFFFFFFFF)
    seq = _validate_int_range(data.get("seq", 0), "seq", 0, 0xFFFF)
    hops = _validate_int_range(data.get("hops", 0), "hops", 0, MAX_HOPS)

    if pkt_type == PacketType.TELEMETRY_HEARTBEAT:
        batt = _validate_int_range(data.get("batt"), "batt", 0, 100)
        sto = _validate_int_range(data.get("sto"), "sto", 0, 100)
        lat = _validate_finite_float(data.get("lat"), "lat", -90.0, 90.0)
        lng = _validate_finite_float(data.get("lng"), "lng", -180.0, 180.0)
        pcnt = _validate_int_range(data.get("pcnt"), "pcnt", 0, 0xFFFF)
        bme_raw = data.get("bme280") or {}
        if not isinstance(bme_raw, dict):
            raise ProtocolValidationError("bme280 must be an object if supplied")
        temp_c = (
            _validate_finite_float(bme_raw["temp_c"], "temp_c", -40.0, 85.0)
            if bme_raw.get("temp_c") is not None
            else None
        )
        humidity_pct = (
            _validate_finite_float(
                bme_raw["humidity_pct"], "humidity_pct", 0.0, 100.0
            )
            if bme_raw.get("humidity_pct") is not None
            else None
        )
        pressure_hpa = (
            _validate_finite_float(
                bme_raw["pressure_hpa"], "pressure_hpa", 0.0, 1200.0
            )
            if bme_raw.get("pressure_hpa") is not None
            else None
        )
        pkt: UplinkPacket = HeartbeatPacket(
            nid=nid,
            rtc=rtc,
            batt=batt,
            lat=lat,
            lng=lng,
            sto=sto,
            pcnt=pcnt,
            bme280=ClimateReading(
                temp_c=temp_c, humidity_pct=humidity_pct, pressure_hpa=pressure_hpa
            ),
            seq=seq,
            hops=hops,
        )
    elif pkt_type == PacketType.DETECTION_EVENT:
        label = _validate_label(data.get("label"))
        conf = _validate_finite_float(data.get("conf"), "conf", 0.0, 1.0)
        batt = (
            _validate_int_range(data["batt"], "batt", 0, 100)
            if data.get("batt") is not None
            else None
        )
        sto = (
            _validate_int_range(data["sto"], "sto", 0, 100)
            if data.get("sto") is not None
            else None
        )
        lat = (
            _validate_finite_float(data["lat"], "lat", -90.0, 90.0)
            if data.get("lat") is not None
            else None
        )
        lng = (
            _validate_finite_float(data["lng"], "lng", -180.0, 180.0)
            if data.get("lng") is not None
            else None
        )
        pkt = DetectionPacket(
            nid=nid,
            rtc=rtc,
            label=label,
            conf=conf,
            batt=batt,
            lat=lat,
            lng=lng,
            sto=sto,
            seq=seq,
            hops=hops,
        )
    elif pkt_type == PacketType.CMD_ACK:
        cmd_seq = _validate_int_range(data.get("cmd_seq"), "cmd_seq", 0, 0xFFFF)
        status_code = _validate_int_range(data.get("status_code"), "status_code", 1, 2)
        pkt = CommandAckPacket(
            nid=nid, cmd_seq=cmd_seq, rtc=rtc, status_code=status_code, hops=hops, seq=seq
        )
    else:
        raise ProtocolValidationError("Unsupported packet type in JSON uplink")

    if replay_window is not None and not replay_window.check_and_update(nid, seq, rtc):
        raise ProtocolValidationError(f"Replay or stale packet rejected for {nid}")
    return pkt


def decode_uplink(
    raw: bytes,
    fleet_secret: bytes,
    allow_unsigned_json: bool = False,
    replay_window: ReplayWindow | None = None,
) -> UplinkPacket:
    """Decode and verify an uplink LoRa binary packet (or dev JSON if enabled)."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ProtocolValidationError("Empty uplink payload")
    raw_bytes = bytes(raw)

    if allow_unsigned_json and raw_bytes.lstrip().startswith(b"{"):
        return _decode_json_uplink(raw_bytes, replay_window)

    return _decode_binary_uplink(raw_bytes, fleet_secret, replay_window)


__all__ = [
    "ClimateReading",
    "CommandAckPacket",
    "DetectionPacket",
    "DownlinkCommandPacket",
    "HeartbeatPacket",
    "PACKET_TYPE_NAMES",
    "ProtocolValidationError",
    "UplinkPacket",
    "decode_downlink_command",
    "decode_uplink",
    "encode_command_ack",
    "encode_detection",
    "encode_downlink_command",
    "encode_heartbeat",
]
