"""NETH wire protocol constants (FR-NOD-01..07, NFR-SEC-03)."""

from enum import IntEnum
import re

MAX_LORA_PAYLOAD_BYTES = 60
MAGIC_BYTE = 0x4E  # 'N' for NETH
HEADER_FORMAT = ">BBB8sHI"
HEADER_SIZE = 17
MIC_SIZE = 4

# Flags packed in low 5 bits of type_and_flags byte
FLAG_HAS_TEMP = 0x01
FLAG_HAS_HUM = 0x02
FLAG_HAS_PRESS = 0x04
FLAG_HAS_TELEM = 0x08
FLAG_RELAYED = 0x10
VALID_FLAGS_MASK = (
    FLAG_HAS_TEMP | FLAG_HAS_HUM | FLAG_HAS_PRESS | FLAG_HAS_TELEM | FLAG_RELAYED
)

NODE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,8}$")
MAX_LABEL_BYTES = 20
MAX_CMD_PARAM_BYTES = 16
MAX_HOPS = 15


class PacketType(IntEnum):
    TELEMETRY_HEARTBEAT = 1
    DETECTION_EVENT = 2
    DOWNLINK_CMD = 3
    CMD_ACK = 4


class CommandCode(IntEnum):
    PERMA_SLEEP = 1
    SHUTDOWN = 2
    SET_HEARTBEAT = 3
    QUERY_STATUS = 4
    EXT_CUSTOM = 255


PACKET_TYPE_NAMES: dict[PacketType, str] = {
    PacketType.TELEMETRY_HEARTBEAT: "TELEMETRY_HEARTBEAT",
    PacketType.DETECTION_EVENT: "DETECTION_EVENT",
    PacketType.DOWNLINK_CMD: "DOWNLINK_CMD",
    PacketType.CMD_ACK: "CMD_ACK",
}

NAME_TO_PACKET_TYPE: dict[str, PacketType] = {
    name: pkt for pkt, name in PACKET_TYPE_NAMES.items()
}

COMMAND_NAME_TO_CODE: dict[str, CommandCode] = {
    "PERMA_SLEEP": CommandCode.PERMA_SLEEP,
    "SHUTDOWN": CommandCode.SHUTDOWN,
    "SET_HEARTBEAT": CommandCode.SET_HEARTBEAT,
    "QUERY_STATUS": CommandCode.QUERY_STATUS,
    "EXT_CUSTOM": CommandCode.EXT_CUSTOM,
}

COMMAND_CODE_TO_NAME: dict[int, str] = {
    int(code): name for name, code in COMMAND_NAME_TO_CODE.items()
}
