from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from shared.schemas import (
    AlertRecord,
    AlertStatus,
    AlertTier,
    BaselineBand,
    DataGapRecord,
    ForecastResult,
    PatientProfile,
    PoseContextFrame,
    SensorHealth,
    TelemetryPacket,
)


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _parse_dt(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


class RPMStorage:
    """Thread-safe SQLite WAL persistence with strict idempotent telemetry ingestion."""

    def __init__(self, db_path: str | Path, gap_threshold_sec: float = 8.0) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.gap_threshold_sec = gap_threshold_sec
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA busy_timeout=5000;")
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS patients (
                    patient_id TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    profile_json TEXT NOT NULL,
                    last_seen_ts TEXT,
                    last_seq INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS telemetry (
                    patient_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    timestamp_iso TEXT NOT NULL,
                    ts_epoch REAL NOT NULL,
                    hr REAL NOT NULL,
                    spo2 REAL NOT NULL,
                    temp_c REAL NOT NULL,
                    rr REAL NOT NULL,
                    systolic_bp REAL NOT NULL,
                    diastolic_bp REAL NOT NULL,
                    activity_level REAL NOT NULL,
                    signal_quality REAL NOT NULL,
                    buffered_offline INTEGER NOT NULL DEFAULT 0,
                    late_arrival INTEGER NOT NULL DEFAULT 0,
                    pose_json TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'simulated',
                    battery_pct REAL,
                    rssi_dbm INTEGER,
                    firmware_version TEXT,
                    sensor_health_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY (patient_id, device_id, seq)
                );

                CREATE INDEX IF NOT EXISTS idx_telemetry_patient_ts
                ON telemetry (patient_id, ts_epoch DESC);

                CREATE TABLE IF NOT EXISTS data_gaps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    patient_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    start_ts TEXT NOT NULL,
                    end_ts TEXT NOT NULL,
                    duration_seconds REAL NOT NULL,
                    expected_seq_start INTEGER NOT NULL,
                    expected_seq_end INTEGER NOT NULL,
                    recovered_packets INTEGER NOT NULL DEFAULT 0,
                    reason TEXT NOT NULL DEFAULT 'connectivity_gap'
                );

                CREATE TABLE IF NOT EXISTS baselines (
                    patient_id TEXT NOT NULL,
                    regime TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (patient_id, regime)
                );

                CREATE TABLE IF NOT EXISTS alerts (
                    alert_id TEXT PRIMARY KEY,
                    patient_id TEXT NOT NULL,
                    patient_name TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    status TEXT NOT NULL,
                    rule_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    explanation TEXT NOT NULL,
                    signals_json TEXT NOT NULL,
                    risk_score INTEGER NOT NULL,
                    activity_context TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    occurrences INTEGER NOT NULL DEFAULT 1,
                    suppressed_duplicates INTEGER NOT NULL DEFAULT 0,
                    acknowledged_by TEXT,
                    resolved_by TEXT,
                    resolution_note TEXT,
                    news2_score INTEGER,
                    is_maintenance INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS forecasts (
                    patient_id TEXT PRIMARY KEY,
                    forecast_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._migrate_columns(cur)
            self._conn.commit()

    def _migrate_columns(self, cur: sqlite3.Cursor) -> None:
        """Idempotently upgrades pre-existing SQLite DB files with new hardware & triage columns."""
        telem_cols = {
            row["name"] for row in cur.execute("PRAGMA table_info(telemetry)").fetchall()
        }
        telem_additions = [
            ("source", "TEXT NOT NULL DEFAULT 'simulated'"),
            ("battery_pct", "REAL"),
            ("rssi_dbm", "INTEGER"),
            ("firmware_version", "TEXT"),
            ("sensor_health_json", "TEXT NOT NULL DEFAULT '{}'"),
        ]
        for col_name, col_def in telem_additions:
            if col_name not in telem_cols:
                cur.execute(f"ALTER TABLE telemetry ADD COLUMN {col_name} {col_def};")

        alert_cols = {
            row["name"] for row in cur.execute("PRAGMA table_info(alerts)").fetchall()
        }
        alert_additions = [
            ("resolution_note", "TEXT"),
            ("news2_score", "INTEGER"),
            ("is_maintenance", "INTEGER NOT NULL DEFAULT 0"),
        ]
        for col_name, col_def in alert_additions:
            if col_name not in alert_cols:
                cur.execute(f"ALTER TABLE alerts ADD COLUMN {col_name} {col_def};")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def upsert_patient(self, profile: PatientProfile) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO patients (patient_id, device_id, profile_json)
                VALUES (?, ?, ?)
                ON CONFLICT(patient_id) DO UPDATE SET
                    device_id=excluded.device_id,
                    profile_json=excluded.profile_json
                """,
                (profile.patient_id, profile.device_id, profile.model_dump_json()),
            )
            self._conn.commit()

    def list_patients(self) -> List[PatientProfile]:
        with self._lock:
            rows = self._conn.execute("SELECT profile_json FROM patients ORDER BY patient_id").fetchall()
            return [PatientProfile.model_validate_json(r["profile_json"]) for r in rows]

    def get_patient(self, patient_id: str) -> Optional[PatientProfile]:
        with self._lock:
            row = self._conn.execute(
                "SELECT profile_json FROM patients WHERE patient_id = ?", (patient_id,)
            ).fetchone()
            return PatientProfile.model_validate_json(row["profile_json"]) if row else None

    def get_patient_sync_meta(self, patient_id: str) -> Tuple[Optional[datetime], int]:
        with self._lock:
            row = self._conn.execute(
                "SELECT last_seen_ts, last_seq FROM patients WHERE patient_id = ?",
                (patient_id,),
            ).fetchone()
            if not row:
                return None, 0
            ts = _parse_dt(row["last_seen_ts"]) if row["last_seen_ts"] else None
            return ts, int(row["last_seq"] or 0)

    def insert_telemetry(
        self, packet: TelemetryPacket
    ) -> Tuple[bool, bool, Optional[DataGapRecord]]:
        """
        Inserts a TelemetryPacket idempotently.
        Returns (inserted, is_late_or_out_of_order, gap_record_if_created).
        """
        with self._lock:
            cur = self._conn.cursor()
            prev = cur.execute(
                """
                SELECT MAX(seq) AS max_seq, MAX(ts_epoch) AS max_ts
                FROM telemetry
                WHERE patient_id = ? AND device_id = ?
                """,
                (packet.patient_id, packet.device_id),
            ).fetchone()
            max_seq = int(prev["max_seq"]) if prev and prev["max_seq"] is not None else 0
            max_ts = float(prev["max_ts"]) if prev and prev["max_ts"] is not None else 0.0

            pkt_epoch = packet.timestamp.timestamp()
            late_arrival = max_seq > 0 and (packet.seq < max_seq or pkt_epoch < max_ts)

            res = cur.execute(
                """
                INSERT OR IGNORE INTO telemetry (
                    patient_id, device_id, seq, timestamp_iso, ts_epoch,
                    hr, spo2, temp_c, rr, systolic_bp, diastolic_bp,
                    activity_level, signal_quality, buffered_offline, late_arrival, pose_json,
                    source, battery_pct, rssi_dbm, firmware_version, sensor_health_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    packet.patient_id,
                    packet.device_id,
                    packet.seq,
                    _iso(packet.timestamp),
                    pkt_epoch,
                    packet.hr,
                    packet.spo2,
                    packet.temp_c,
                    packet.rr,
                    packet.systolic_bp,
                    packet.diastolic_bp,
                    packet.activity_level,
                    packet.signal_quality,
                    int(packet.buffered_offline),
                    int(late_arrival),
                    packet.pose_context.model_dump_json(),
                    packet.source,
                    packet.battery_pct,
                    packet.rssi_dbm,
                    packet.firmware_version,
                    packet.sensor_health.model_dump_json(),
                ),
            )
            if res.rowcount == 0:
                return False, late_arrival, None

            gap_created: Optional[DataGapRecord] = None

            if late_arrival and packet.buffered_offline:
                # Reconcile buffered replay inside any previously recorded gap window
                cur.execute(
                    """
                    UPDATE data_gaps
                    SET recovered_packets = recovered_packets + 1
                    WHERE patient_id = ? AND device_id = ?
                      AND ? BETWEEN expected_seq_start AND expected_seq_end
                    """,
                    (packet.patient_id, packet.device_id, packet.seq),
                )

            if max_seq > 0 and not late_arrival:
                dt = pkt_epoch - max_ts
                seq_diff = packet.seq - max_seq
                if seq_diff > 1 or dt > self.gap_threshold_sec:
                    start_dt = datetime.fromtimestamp(max_ts, tz=timezone.utc)
                    gap_created = DataGapRecord(
                        patient_id=packet.patient_id,
                        device_id=packet.device_id,
                        start_ts=start_dt,
                        end_ts=packet.timestamp,
                        duration_seconds=round(max(0.0, dt), 1),
                        expected_seq_start=max_seq + 1,
                        expected_seq_end=max(max_seq + 1, packet.seq - 1),
                        recovered_packets=1 if packet.buffered_offline else 0,
                    )
                    cur.execute(
                        """
                        INSERT INTO data_gaps (
                            patient_id, device_id, start_ts, end_ts, duration_seconds,
                            expected_seq_start, expected_seq_end, recovered_packets, reason
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            gap_created.patient_id,
                            gap_created.device_id,
                            _iso(gap_created.start_ts),
                            _iso(gap_created.end_ts),
                            gap_created.duration_seconds,
                            gap_created.expected_seq_start,
                            gap_created.expected_seq_end,
                            gap_created.recovered_packets,
                            gap_created.reason,
                        ),
                    )

            cur.execute(
                """
                UPDATE patients
                SET last_seen_ts = CASE
                        WHEN last_seen_ts IS NULL OR ? > last_seen_ts THEN ?
                        ELSE last_seen_ts
                    END,
                    last_seq = MAX(COALESCE(last_seq, 0), ?)
                WHERE patient_id = ?
                """,
                (_iso(packet.timestamp), _iso(packet.timestamp), packet.seq, packet.patient_id),
            )
            self._conn.commit()
            return True, late_arrival, gap_created

    def get_telemetry(
        self, patient_id: str, limit: int = 120
    ) -> List[TelemetryPacket]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM telemetry
                    WHERE patient_id = ?
                    ORDER BY ts_epoch DESC, seq DESC
                    LIMIT ?
                ) sub
                ORDER BY ts_epoch ASC, seq ASC
                """,
                (patient_id, limit),
            ).fetchall()
            out: List[TelemetryPacket] = []
            for r in rows:
                keys = r.keys()
                raw_sh = r["sensor_health_json"] if "sensor_health_json" in keys and r["sensor_health_json"] else "{}"
                out.append(
                    TelemetryPacket(
                        device_id=r["device_id"],
                        patient_id=r["patient_id"],
                        seq=r["seq"],
                        timestamp=_parse_dt(r["timestamp_iso"]),
                        hr=r["hr"],
                        spo2=r["spo2"],
                        temp_c=r["temp_c"],
                        rr=r["rr"],
                        systolic_bp=r["systolic_bp"],
                        diastolic_bp=r["diastolic_bp"],
                        activity_level=r["activity_level"],
                        signal_quality=r["signal_quality"],
                        buffered_offline=bool(r["buffered_offline"]),
                        pose_context=PoseContextFrame.model_validate_json(r["pose_json"]),
                        source=(r["source"] if "source" in keys and r["source"] else "simulated"),
                        battery_pct=r["battery_pct"] if "battery_pct" in keys else None,
                        rssi_dbm=r["rssi_dbm"] if "rssi_dbm" in keys else None,
                        firmware_version=r["firmware_version"] if "firmware_version" in keys else None,
                        sensor_health=SensorHealth.model_validate_json(raw_sh),
                    )
                )
            return out

    def count_telemetry(self, patient_id: Optional[str] = None) -> int:
        with self._lock:
            if patient_id:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS c FROM telemetry WHERE patient_id = ?", (patient_id,)
                ).fetchone()
            else:
                row = self._conn.execute("SELECT COUNT(*) AS c FROM telemetry").fetchone()
            return int(row["c"]) if row else 0

    def get_gaps(self, patient_id: str, limit: int = 20) -> List[DataGapRecord]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM data_gaps
                WHERE patient_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (patient_id, limit),
            ).fetchall()
            return [
                DataGapRecord(
                    patient_id=r["patient_id"],
                    device_id=r["device_id"],
                    start_ts=_parse_dt(r["start_ts"]),
                    end_ts=_parse_dt(r["end_ts"]),
                    duration_seconds=r["duration_seconds"],
                    expected_seq_start=r["expected_seq_start"],
                    expected_seq_end=r["expected_seq_end"],
                    recovered_packets=r["recovered_packets"],
                    reason=r["reason"],
                )
                for r in rows
            ]

    def save_baseline(self, patient_id: str, band: BaselineBand, updated_at: datetime) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO baselines (patient_id, regime, state_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(patient_id, regime) DO UPDATE SET
                    state_json=excluded.state_json,
                    updated_at=excluded.updated_at
                """,
                (patient_id, band.regime, band.model_dump_json(), _iso(updated_at)),
            )
            self._conn.commit()

    def get_baselines(self, patient_id: str) -> Dict[str, BaselineBand]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT regime, state_json FROM baselines WHERE patient_id = ?", (patient_id,)
            ).fetchall()
            return {r["regime"]: BaselineBand.model_validate_json(r["state_json"]) for r in rows}

    def save_alert(self, alert: AlertRecord) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO alerts (
                    alert_id, patient_id, patient_name, tier, status, rule_key,
                    title, explanation, signals_json, risk_score, activity_context,
                    created_at, updated_at, occurrences, suppressed_duplicates,
                    acknowledged_by, resolved_by, resolution_note, news2_score, is_maintenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(alert_id) DO UPDATE SET
                    tier=excluded.tier,
                    status=excluded.status,
                    title=excluded.title,
                    explanation=excluded.explanation,
                    signals_json=excluded.signals_json,
                    risk_score=excluded.risk_score,
                    activity_context=excluded.activity_context,
                    updated_at=excluded.updated_at,
                    occurrences=excluded.occurrences,
                    suppressed_duplicates=excluded.suppressed_duplicates,
                    acknowledged_by=excluded.acknowledged_by,
                    resolved_by=excluded.resolved_by,
                    resolution_note=excluded.resolution_note,
                    news2_score=excluded.news2_score,
                    is_maintenance=excluded.is_maintenance
                """,
                (
                    alert.alert_id,
                    alert.patient_id,
                    alert.patient_name,
                    alert.tier,
                    alert.status,
                    alert.rule_key,
                    alert.title,
                    alert.explanation,
                    json.dumps(alert.signal_breakdown),
                    alert.risk_score,
                    alert.activity_context,
                    _iso(alert.created_at),
                    _iso(alert.updated_at),
                    alert.occurrences,
                    alert.suppressed_duplicates,
                    alert.acknowledged_by,
                    alert.resolved_by,
                    alert.resolution_note,
                    alert.news2_score,
                    int(alert.is_maintenance),
                ),
            )
            self._conn.commit()

    def list_alerts(self, patient_id: Optional[str] = None, limit: int = 100) -> List[AlertRecord]:
        with self._lock:
            if patient_id:
                rows = self._conn.execute(
                    "SELECT * FROM alerts WHERE patient_id = ? ORDER BY updated_at DESC LIMIT ?",
                    (patient_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM alerts ORDER BY updated_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [
                AlertRecord(
                    alert_id=r["alert_id"],
                    patient_id=r["patient_id"],
                    patient_name=r["patient_name"],
                    tier=r["tier"],
                    status=r["status"],
                    rule_key=r["rule_key"],
                    title=r["title"],
                    explanation=r["explanation"],
                    signal_breakdown=json.loads(r["signals_json"]),
                    risk_score=r["risk_score"],
                    activity_context=r["activity_context"],
                    created_at=_parse_dt(r["created_at"]),
                    updated_at=_parse_dt(r["updated_at"]),
                    occurrences=r["occurrences"],
                    suppressed_duplicates=r["suppressed_duplicates"],
                    acknowledged_by=r["acknowledged_by"],
                    resolved_by=r["resolved_by"],
                    resolution_note=r["resolution_note"] if "resolution_note" in r.keys() else None,
                    news2_score=r["news2_score"] if "news2_score" in r.keys() else None,
                    is_maintenance=bool(r["is_maintenance"]) if "is_maintenance" in r.keys() else False,
                )
                for r in rows
            ]

    def save_forecast(self, forecast: ForecastResult) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO forecasts (patient_id, forecast_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(patient_id) DO UPDATE SET
                    forecast_json=excluded.forecast_json,
                    updated_at=excluded.updated_at
                """,
                (forecast.patient_id, forecast.model_dump_json(), _iso(forecast.computed_at)),
            )
            self._conn.commit()

    def get_forecast(self, patient_id: str) -> Optional[ForecastResult]:
        with self._lock:
            row = self._conn.execute(
                "SELECT forecast_json FROM forecasts WHERE patient_id = ?", (patient_id,)
            ).fetchone()
            return ForecastResult.model_validate_json(row["forecast_json"]) if row else None

    def clear_runtime_data(self) -> None:
        """Clears streamed telemetry, baselines, gaps, alerts, and forecasts while preserving patient registry."""
        with self._lock:
            cur = self._conn.cursor()
            cur.executescript(
                """
                DELETE FROM telemetry;
                DELETE FROM data_gaps;
                DELETE FROM baselines;
                DELETE FROM alerts;
                DELETE FROM forecasts;
                UPDATE patients SET last_seen_ts = NULL, last_seq = 0;
                """
            )
            self._migrate_columns(cur)
            self._conn.commit()

    def _migrate_columns(self, cur: sqlite3.Cursor) -> None:
        """Idempotently upgrades pre-existing SQLite DB files with new hardware & triage columns."""
        telem_cols = {
            row["name"] for row in cur.execute("PRAGMA table_info(telemetry)").fetchall()
        }
        telem_additions = [
            ("source", "TEXT NOT NULL DEFAULT 'simulated'"),
            ("battery_pct", "REAL"),
            ("rssi_dbm", "INTEGER"),
            ("firmware_version", "TEXT"),
            ("sensor_health_json", "TEXT NOT NULL DEFAULT '{}'"),
        ]
        for col_name, col_def in telem_additions:
            if col_name not in telem_cols:
                cur.execute(f"ALTER TABLE telemetry ADD COLUMN {col_name} {col_def};")

        alert_cols = {
            row["name"] for row in cur.execute("PRAGMA table_info(alerts)").fetchall()
        }
        alert_additions = [
            ("resolution_note", "TEXT"),
            ("news2_score", "INTEGER"),
            ("is_maintenance", "INTEGER NOT NULL DEFAULT 0"),
        ]
        for col_name, col_def in alert_additions:
            if col_name not in alert_cols:
                cur.execute(f"ALTER TABLE alerts ADD COLUMN {col_name} {col_def};")
