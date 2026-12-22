from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import List, Tuple

from shared.schemas import TelemetryPacket


class LocalPacketBuffer:
    """Bounded persistent FIFO store-and-forward buffer backed by local SQLite."""

    def __init__(self, db_path: str | Path, max_packets: int = 5000) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_packets = max_packets
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_packets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    patient_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    ts_epoch REAL NOT NULL,
                    payload_json TEXT NOT NULL,
                    UNIQUE(patient_id, device_id, seq)
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def enqueue(self, packet: TelemetryPacket) -> int:
        buffered = packet.model_copy(update={"buffered_offline": True})
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO pending_packets (
                    patient_id, device_id, seq, ts_epoch, payload_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    buffered.patient_id,
                    buffered.device_id,
                    buffered.seq,
                    buffered.timestamp.timestamp(),
                    buffered.model_dump_json(),
                ),
            )
            count = self.size()
            if count > self.max_packets:
                excess = count - self.max_packets
                self._conn.execute(
                    """
                    DELETE FROM pending_packets WHERE id IN (
                        SELECT id FROM pending_packets ORDER BY ts_epoch ASC, seq ASC LIMIT ?
                    )
                    """,
                    (excess,),
                )
            self._conn.commit()
            return self.size()

    def peek_ordered(self, limit: int = 200) -> List[Tuple[int, TelemetryPacket]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, payload_json FROM pending_packets
                ORDER BY ts_epoch ASC, seq ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [(int(r["id"]), TelemetryPacket.model_validate_json(r["payload_json"])) for r in rows]

    def remove_ids(self, row_ids: List[int]) -> None:
        if not row_ids:
            return
        with self._lock:
            placeholders = ",".join("?" for _ in row_ids)
            self._conn.execute(f"DELETE FROM pending_packets WHERE id IN ({placeholders})", row_ids)
            self._conn.commit()

    def size(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM pending_packets").fetchone()
            return int(row["c"]) if row else 0
