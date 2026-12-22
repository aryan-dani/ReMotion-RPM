from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.alert_engine import AlertEngine
from backend.app import create_app
from backend.baseline_engine import BaselineEngine
from backend.config import load_config
from backend.detectors import AnomalyDetector, compute_news2_reference
from backend.storage import RPMStorage
from shared.schemas import DetectionExplanation, PoseContextFrame, SensorHealth, TelemetryPacket
from simulator.esp32_replay import run_replay
from simulator.profiles import get_patient_profiles


def _mk(
    patient_id: str,
    seq: int,
    hr: float = 70.0,
    spo2: float = 97.0,
    rr: float = 15.0,
    sbp: float = 122.0,
    dbp: float = 78.0,
    state: str = "rest",
    quality: float = 1.0,
    battery_pct: float | None = 85.0,
    source: str = "esp32_band",
) -> TelemetryPacket:
    return TelemetryPacket(
        device_id=f"esp32-{patient_id[-2:]}",
        patient_id=patient_id,
        seq=seq,
        timestamp=datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=seq * 2),
        hr=hr,
        spo2=spo2,
        temp_c=36.7,
        rr=rr,
        systolic_bp=sbp,
        diastolic_bp=dbp,
        activity_level=0.8 if state == "exercise" else 0.1,
        signal_quality=quality,
        source=source,  # type: ignore[arg-type]
        battery_pct=battery_pct,
        rssi_dbm=-62,
        firmware_version="0.1.0-ref",
        sensor_health=SensorHealth(ppg_ok=quality >= 0.65, bp_source="ble_cuff"),
        pose_context=PoseContextFrame(activity_state=state),  # type: ignore[arg-type]
    )


def test_beta_blocker_bradycardia_rr_diastolic_and_maintenance(tmp_path):
    cfg = load_config()
    storage = RPMStorage(tmp_path / "hc03.db")
    base = BaselineEngine(storage, cfg)
    det = AnomalyDetector(base, cfg)
    eng = AlertEngine(storage, cfg)

    # Lakshmi Iyer (patient-08) has beta_blocker=True (resting HR 55, floor 42)
    lakshmi = get_patient_profiles()[7]
    assert lakshmi.beta_blocker is True
    storage.upsert_patient(lakshmi)

    # Warm up resting baseline cleanly
    for s in range(1, 22):
        p = _mk(lakshmi.patient_id, s, hr=55.0)
        bands = base.update(lakshmi, p)
        det.evaluate(lakshmi, p, bands)

    # HR=45 on beta-blocker is above 42 floor (no bradycardia); HR=39 triggers beta-blocker adjusted bradycardia
    hits_45 = []
    for s in range(22, 25):
        hits_45 = det.evaluate(lakshmi, _mk(lakshmi.patient_id, s, hr=45.0), bands)
    assert not any(h.rule_key == "resting_bradycardia" for h in hits_45)

    hits_39 = []
    for s in range(25, 28):
        hits_39 = det.evaluate(lakshmi, _mk(lakshmi.patient_id, s, hr=39.0), bands)
    assert any(h.rule_key == "resting_bradycardia" and "beta-blocker" in h.rationale for h in hits_39)

    # Standalone resting tachypnea (RR=26) and diastolic hypertension (DBP=102)
    hits_rr = []
    for s in range(28, 33):
        hits_rr = det.evaluate(lakshmi, _mk(lakshmi.patient_id, s, hr=55.0, rr=26.0, dbp=102.0), bands)
    assert any(h.rule_key == "respiratory_rate_abnormal" for h in hits_rr)
    assert any(h.rule_key == "blood_pressure_abnormal" and h.signal == "diastolic_bp" for h in hits_rr)

    # Sustained poor signal quality + low battery -> maintenance info alerts that NEVER escalate to critical
    maint = []
    for s in range(33, 40):
        maint = det.evaluate(lakshmi, _mk(lakshmi.patient_id, s, quality=0.1, battery_pct=15.0), bands)
    m_keys = {m.rule_key for m in maint}
    assert "sensor_detached" in m_keys and "battery_low" in m_keys
    alerts = eng.process_detections(lakshmi, _mk(lakshmi.patient_id, 40, quality=0.1, battery_pct=15.0), maint)
    assert all(a.is_maintenance for a in alerts)
    assert not any(a.rule_key == "multi_signal_escalation" for a in alerts)
    assert not any(a.tier == "critical" for a in alerts)

    # NEWS2 reference sanity check
    assert compute_news2_reference(_mk("patient-01", 1, hr=72, spo2=97, rr=16, sbp=122)) == 0
    assert compute_news2_reference(_mk("patient-01", 2, hr=135, spo2=89, rr=28, sbp=88)) >= 9
    storage.close()


def test_legacy_sqlite_migration_export_cors_and_esp32_replay(tmp_path):
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE telemetry (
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
            PRIMARY KEY (patient_id, device_id, seq)
        );
        CREATE TABLE alerts (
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
            resolved_by TEXT
        );
        """
    )
    conn.commit()
    conn.close()

    # Boot app directly against legacy schema -> auto-migrates cleanly without errors
    app = create_app(db_path=legacy_db)
    token = load_config()["resolved_api_token"]
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        pkt = _mk("patient-01", 1, battery_pct=18.5)
        r = client.post("/api/ingest/packet", json=pkt.model_dump(mode="json"), headers=headers)
        assert r.status_code == 200

        # Confirm hardware metadata round-trip + CORS allowlist
        detail = client.get("/api/patients/patient-01/detail", headers=headers).json()
        assert detail["telemetry"][0]["source"] == "esp32_band"
        assert detail["telemetry"][0]["battery_pct"] == 18.5
        assert detail["device_status"]["sensor_health"]["bp_source"] == "ble_cuff"

        # Confirm CSV and JSON shift summary exports
        csv_resp = client.get("/api/patients/patient-01/export", params={"format": "csv"}, headers=headers)
        assert csv_resp.status_code == 200
        assert "bp_source" in csv_resp.text and "esp32_band" in csv_resp.text
        json_resp = client.get("/api/patients/patient-01/export", params={"format": "json"}, headers=headers)
        assert json_resp.status_code == 200
        assert json_resp.json()["telemetry_count"] == 1

        # Confirm CORS restricts disallowed origin
        cors_bad = client.options(
            "/api/patients",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
        )
        assert cors_bad.headers.get("access-control-allow-origin") is None

        # Confirm resolve note persists
        client.post(
            "/api/simulator/demo/inject",
            json={"patient_id": "patient-01", "scenario": "resting_tachycardia", "duration_ticks": 4},
            headers=headers,
        )
        alerts = client.get("/api/alerts", params={"patient_id": "patient-01"}, headers=headers).json()["alerts"]
        aid = alerts[0]["alert_id"]
        res = client.post(
            f"/api/alerts/{aid}/resolve",
            json={"clinician": "Dr. Audit", "note": "Verified seated rest; hydrated"},
            headers=headers,
        )
        assert res.status_code == 200
        assert res.json()["alert"]["resolution_note"] == "Verified seated rest; hydrated"

    # Confirm virtual ESP32 replay CLI dry-run works cleanly
    replay_summary = run_replay(dry_run=True, count=20, outage_demo=True)
    assert replay_summary["generated"] == 20
    assert replay_summary["replayed"] >= 5
