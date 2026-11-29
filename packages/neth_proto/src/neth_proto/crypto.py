"""Cryptographic primitives and anti-replay protection for NETH LoRa packets."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import hmac
from threading import Lock

from .constants import MIC_SIZE, NODE_ID_RE

_HKDF_SALT = b"neth-lora-v1-salt"


def derive_node_key(fleet_secret: bytes, node_id: str) -> bytes:
    """Derive a unique 32-byte per-node symmetric key via HKDF-SHA256."""
    if not isinstance(fleet_secret, (bytes, bytearray)) or len(fleet_secret) < 16:
        raise ValueError("fleet_secret must be bytes of at least 16 bytes")
    if not NODE_ID_RE.match(node_id):
        raise ValueError(f"Invalid node_id for key derivation: {node_id!r}")

    prk = hmac.new(_HKDF_SALT, bytes(fleet_secret), hashlib.sha256).digest()
    info = b"neth-node-key:" + node_id.encode("ascii")
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()


def compute_mic(key: bytes, payload_without_mic: bytes) -> bytes:
    """Compute a 4-byte truncated HMAC-SHA256 message integrity code."""
    return hmac.new(key, payload_without_mic, hashlib.sha256).digest()[:MIC_SIZE]


def verify_mic(key: bytes, payload_without_mic: bytes, mic: bytes) -> bool:
    """Constant-time verification of the 4-byte truncated HMAC-SHA256 MIC."""
    if len(mic) != MIC_SIZE:
        return False
    expected = compute_mic(key, payload_without_mic)
    return hmac.compare_digest(expected, mic)


@dataclass
class _NodeWindowState:
    highest_seq: int
    highest_rtc: int
    seen_seqs: set[int] = field(default_factory=set)


class ReplayWindow:
    """Thread-safe per-node sliding anti-replay window over (seq, rtc)."""

    def __init__(self, window_size: int = 64, max_rtc_backstep_sec: int = 300) -> None:
        if window_size < 1 or window_size > 1024:
            raise ValueError("window_size must be in 1..1024")
        self._window_size = window_size
        self._max_rtc_backstep_sec = max_rtc_backstep_sec
        self._nodes: dict[str, _NodeWindowState] = {}
        self._lock = Lock()

    def check_and_update(self, node_id: str, seq: int, rtc: int) -> bool:
        """Return True if packet is fresh and record it; False if replayed/stale."""
        if not (0 <= seq <= 0xFFFF):
            return False
        with self._lock:
            state = self._nodes.get(node_id)
            if state is None:
                self._nodes[node_id] = _NodeWindowState(
                    highest_seq=seq,
                    highest_rtc=rtc,
                    seen_seqs={seq},
                )
                return True

            if rtc < state.highest_rtc - self._max_rtc_backstep_sec:
                return False

            ahead = (seq - state.highest_seq) & 0xFFFF
            if 1 <= ahead < 0x8000:
                state.highest_seq = seq
                if rtc > state.highest_rtc:
                    state.highest_rtc = rtc
                state.seen_seqs.add(seq)
                # Keep only entries within the sliding window behind highest_seq.
                state.seen_seqs = {
                    s
                    for s in state.seen_seqs
                    if ((state.highest_seq - s) & 0xFFFF) < self._window_size
                }
                return True

            behind = (state.highest_seq - seq) & 0xFFFF
            if behind < self._window_size and seq not in state.seen_seqs:
                state.seen_seqs.add(seq)
                if rtc > state.highest_rtc:
                    state.highest_rtc = rtc
                return True

            return False

    def reset_node(self, node_id: str) -> None:
        """Clear replay state for a specific node."""
        with self._lock:
            self._nodes.pop(node_id, None)
