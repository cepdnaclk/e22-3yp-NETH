"""Durable SQLite WAL store-and-forward offline buffer (FR-BUF-01..03, NFR-REL-01)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from threading import Lock
from typing import Any, Sequence


@dataclass(frozen=True, slots=True)
class BufferedUplink:
    id: int
    topic: str
    payload: dict[str, Any]
    device_rtc: int
    gateway_received_at: str
    attempts: int


@dataclass(frozen=True, slots=True)
class BufferedImage:
    id: int
    file_path: str
    checksum_sha256: str
    node_id: str | None
    captured_at: str | None
    created_at: str
    attempts: int


class OfflineBuffer:
    """Thread-safe SQLite WAL queue surviving outages and process restarts."""

    def __init__(self, db_path: Path | str, max_entries: int = 50_000) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._max_entries = max_entries
        self._lock = Lock()
        self._overflow_evicted_count = 0

        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=FULL;")
            self._conn.execute("PRAGMA temp_store=MEMORY;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS uplink_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    topic TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    device_rtc INTEGER NOT NULL,
                    gateway_received_at TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS image_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_path TEXT NOT NULL,
                    checksum_sha256 TEXT NOT NULL,
                    node_id TEXT,
                    captured_at TEXT,
                    created_at TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            self._conn.commit()

    @property
    def overflow_evicted_count(self) -> int:
        with self._lock:
            return self._overflow_evicted_count

    def enqueue_uplink(
        self,
        topic: str,
        payload: dict[str, Any],
        device_rtc: int,
        gateway_received_at: str,
    ) -> int:
        serialized = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        with self._lock:
            cur = self._conn.execute("SELECT COUNT(*) FROM uplink_queue")
            count = int(cur.fetchone()[0])
            if count >= self._max_entries:
                excess = count - self._max_entries + 1
                self._conn.execute(
                    """
                    DELETE FROM uplink_queue
                    WHERE id IN (SELECT id FROM uplink_queue ORDER BY id ASC LIMIT ?)
                    """,
                    (excess,),
                )
                self._overflow_evicted_count += excess

            cur = self._conn.execute(
                """
                INSERT INTO uplink_queue (topic, payload_json, device_rtc, gateway_received_at)
                VALUES (?, ?, ?, ?)
                """,
                (topic, serialized, int(device_rtc), gateway_received_at),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def peek_uplink_batch(self, limit: int = 100) -> list[BufferedUplink]:
        if limit < 1:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, topic, payload_json, device_rtc, gateway_received_at, attempts
                FROM uplink_queue
                ORDER BY id ASC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [
            BufferedUplink(
                id=int(row["id"]),
                topic=str(row["topic"]),
                payload=json.loads(row["payload_json"]),
                device_rtc=int(row["device_rtc"]),
                gateway_received_at=str(row["gateway_received_at"]),
                attempts=int(row["attempts"]),
            )
            for row in rows
        ]

    def ack_uplink_ids(self, ids: Sequence[int]) -> int:
        id_list = [int(i) for i in ids]
        if not id_list:
            return 0
        placeholders = ",".join("?" for _ in id_list)
        with self._lock:
            cur = self._conn.execute(
                f"DELETE FROM uplink_queue WHERE id IN ({placeholders})", id_list
            )
            self._conn.commit()
            return cur.rowcount

    def increment_uplink_attempts(self, ids: Sequence[int]) -> None:
        id_list = [int(i) for i in ids]
        if not id_list:
            return
        placeholders = ",".join("?" for _ in id_list)
        with self._lock:
            self._conn.execute(
                f"UPDATE uplink_queue SET attempts = attempts + 1 WHERE id IN ({placeholders})",
                id_list,
            )
            self._conn.commit()

    def uplink_depth(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM uplink_queue").fetchone()
            return int(row[0])

    def enqueue_image(
        self,
        file_path: str,
        checksum_sha256: str,
        node_id: str | None = None,
        captured_at: str | None = None,
    ) -> int:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO image_queue (file_path, checksum_sha256, node_id, captured_at, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (file_path, checksum_sha256, node_id, captured_at, now_iso),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def peek_image_batch(self, limit: int = 20) -> list[BufferedImage]:
        if limit < 1:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, file_path, checksum_sha256, node_id, captured_at, created_at, attempts
                FROM image_queue
                ORDER BY id ASC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [
            BufferedImage(
                id=int(row["id"]),
                file_path=str(row["file_path"]),
                checksum_sha256=str(row["checksum_sha256"]),
                node_id=row["node_id"],
                captured_at=row["captured_at"],
                created_at=str(row["created_at"]),
                attempts=int(row["attempts"]),
            )
            for row in rows
        ]

    def ack_image_ids(self, ids: Sequence[int]) -> int:
        id_list = [int(i) for i in ids]
        if not id_list:
            return 0
        placeholders = ",".join("?" for _ in id_list)
        with self._lock:
            cur = self._conn.execute(
                f"DELETE FROM image_queue WHERE id IN ({placeholders})", id_list
            )
            self._conn.commit()
            return cur.rowcount

    def image_depth(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM image_queue").fetchone()
            return int(row[0])

    def depth(self) -> int:
        with self._lock:
            u = int(self._conn.execute("SELECT COUNT(*) FROM uplink_queue").fetchone()[0])
            i = int(self._conn.execute("SELECT COUNT(*) FROM image_queue").fetchone()[0])
            return u + i

    def close(self) -> None:
        with self._lock:
            self._conn.close()
