from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.alert_engine import AlertEngine
from backend.app import create_app
from backend.baseline_engine import BaselineEngine
from backend.config import load_config
from backend.forecaster import TrendForecaster
from backend.storage import RPMStorage
from shared.schemas import DetectionExplanation, PoseContextFrame, TelemetryPacket
from simulator.profiles import get_patient_profiles


def _pkt(
    patient_id: str,
    seq: int,
    hr: float = 72.0,
    spo2: float = 97.0,
    temp_c: float = 36.7,
    rr: float = 15.0,
    sbp: float = 122.0,
    state: str = "rest",
    rom: float = 10.0,
    fall: bool = False,
    fall_conf: float = 0.0,
) -> TelemetryPacket:
    return TelemetryPacket(
        device_id=f"wearable-{patient_id[-2:]}",
        patient_id=patient_id,
        seq=seq,
        timestamp=datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=seq * 2),
        hr=hr,
        spo2=spo2,
        temp_c=temp_c,
        rr=rr,
        systolic_bp=sbp,
        diastolic_bp=78.0,
        activity_level=0.8 if state == "exercise" else 0.1,
        signal_quality=1.0,
        pose_context=PoseContextFrame(
            activity_state=state,  # type: ignore[arg-type]
            exercise_type="seated_knee_extension" if state == "exercise" else "none",
            rom_deg=rom,
            fall_detected=fall,
            fall_confidence=fall_conf,
        ),
    )


def test_forecaster_detects_slow_deterioration_and_ignores_exercise(tmp_path):
    cfg = load_config()
    storage = RPMStorage(tmp_path / "fc.db")
    base = BaselineEngine(storage, cfg)
    fc = TrendForecaster(base, cfg)
    profile = get_patient_profiles()[4]  # Suresh resting HR=74, SpO2=95.2, Temp=36.8
    storage.upsert_patient(profile)

    history = []
    # 20 clean rest ticks + 12 normal exercise ticks (must NOT corrupt rest forecast)
    for seq in range(1, 21):
        pkt = _pkt(profile.patient_id, seq, hr=74.0, spo2=95.2, temp_c=36.8, rr=18.0, state="rest")
        bands = base.update(profile, pkt)
        storage.insert_telemetry(pkt)
        history.append(pkt)
    for seq in range(21, 33):
        pkt = _pkt(profile.patient_id, seq, hr=116.0, spo2=95.1, temp_c=36.8, rr=24.0, state="exercise", rom=75.0)
        bands = base.update(profile, pkt)
        storage.insert_telemetry(pkt)
        history.append(pkt)

    stable_fc = fc.predict(profile, history, bands)
    assert stable_fc is not None
    assert stable_fc.deterioration_flag is False
    assert stable_fc.trajectory in ("stable", "improving")

    # Now inject slow resting drift over 24 steps
    for step in range(24):
        frac = (step + 1) / 24.0
        pkt = _pkt(
            profile.patient_id,
            33 + step,
            hr=74.0 + 18.0 * frac,
            spo2=95.2 - 3.6 * frac,
            temp_c=36.8 + 0.75 * frac,
            rr=18.0 + 4.5 * frac,
            state="rest",
        )
        history.append(pkt)

    drift_fc = fc.predict(profile, history, bands)
    assert drift_fc is not None
    assert drift_fc.deterioration_flag is True
    assert drift_fc.trajectory == "deteriorating"
    assert drift_fc.projected_spo2 < 93.0
    assert drift_fc.horizon_steps == 12
    assert drift_fc.horizon_sim_sec > 0
    assert "sim" in drift_fc.horizon_label
    storage.close()


def test_alert_escalation_dedup_autoresolve_and_offline_watchdog(tmp_path):
    cfg = load_config()
    storage = RPMStorage(tmp_path / "al.db")
    eng = AlertEngine(storage, cfg)
    profile = get_patient_profiles()[0]
    storage.upsert_patient(profile)

    pkt1 = _pkt(profile.patient_id, 1, spo2=86.5, fall=True, fall_conf=0.95, state="fall")
    dets = [
        DetectionExplanation(
            rule_key="fall_detected",
            tier="critical",
            signal="pose_fall",
            observed_value=0.95,
            baseline_ref="fall_conf < 0.70",
            deviation_z=5.0,
            activity_context="fall",
            title="Fall Detected",
            rationale="Fall occurred",
        ),
        DetectionExplanation(
            rule_key="spo2_desaturation",
            tier="critical",
            signal="spo2",
            observed_value=86.5,
            baseline_ref="96.8%",
            deviation_z=8.0,
            activity_context="fall",
            title="SpO2 Desaturation",
            rationale="SpO2 fell to 86.5%",
        ),
    ]
    alerts_1 = eng.process_detections(profile, pkt1, dets)
    assert len(alerts_1) == 1
    assert alerts_1[0].tier == "critical"
    assert alerts_1[0].rule_key == "multi_signal_escalation"
    assert alerts_1[0].risk_score >= 80
    storage.save_alert(alerts_1[0])

    # Within cooldown (2s later), repeat same composite must deduplicate
    pkt2 = _pkt(profile.patient_id, 2, spo2=86.5, fall=True, fall_conf=0.95, state="fall")
    alerts_2 = eng.process_detections(profile, pkt2, dets)
    assert alerts_2[0].suppressed_duplicates == 1
    assert alerts_2[0].alert_id == alerts_1[0].alert_id

    # Clean recovery streak (>= 4 clean ticks) auto-resolves active alert
    resolved = None
    for s in range(3, 8):
        clean_pkt = _pkt(profile.patient_id, s, hr=71.0, spo2=97.0, state="rest")
        res = eng.process_detections(profile, clean_pkt, [])
        if any(a.status == "auto_resolved" for a in res):
            resolved = next(a for a in res if a.status == "auto_resolved")
    assert resolved is not None

    # Offline watchdog test: silence >= 30s triggers 'device_offline_too_long'
    storage.insert_telemetry(_pkt(profile.patient_id, 8))
    late_now = datetime(2026, 12, 18, 12, 2, 0, tzinfo=timezone.utc)
    off_alerts = eng.check_offline_watchdogs(late_now)
    assert any(a.rule_key == "device_offline_too_long" for a in off_alerts)

    # Clinician acknowledge + resolve persistence check
    alt_id = off_alerts[0].alert_id
    ack = eng.acknowledge(alt_id, clinician="Dr. Mehta")
    assert ack is not None and ack.status == "acknowledged" and ack.acknowledged_by == "Dr. Mehta"
    res = eng.resolve(alt_id, clinician="Dr. Mehta")
    assert res is not None and res.status == "resolved"
    storage.close()


def test_end_to_end_api_inject_ack_resolve_and_live_pose(tmp_path):
    app = create_app(db_path=tmp_path / "e2e.db")
    token = load_config()["resolved_api_token"]
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        # Exercise on live camera mode raises HR realistically while keeping 0 alerts and tracking ablation count
        for rep in range(1, 5):
            r = client.post(
                "/api/pose/live",
                params={"patient_id": "patient-01"},
                json=PoseContextFrame(
                    activity_state="exercise",
                    exercise_type="seated_knee_extension",
                    rep_count=rep,
                    rep_quality=93.0,
                    rom_deg=92.0,
                    movement_speed=0.25,
                ).model_dump(mode="json"),
                headers=headers,
            )
            assert r.status_code == 200

        # Manually inject resting tachycardia on patient-01
        inj = client.post(
            "/api/simulator/demo/inject",
            json={"patient_id": "patient-01", "scenario": "resting_tachycardia", "duration_ticks": 6},
            headers=headers,
        )
        assert inj.status_code == 200

        alerts = client.get("/api/alerts", params={"patient_id": "patient-01"}, headers=headers).json()["alerts"]
        assert len(alerts) >= 1
        alert_id = alerts[0]["alert_id"]

        ack = client.post(
            f"/api/alerts/{alert_id}/acknowledge",
            json={"clinician": "Nurse Priya"},
            headers=headers,
        )
        assert ack.status_code == 200
        assert ack.json()["alert"]["status"] == "acknowledged"

        res = client.post(
            f"/api/alerts/{alert_id}/resolve",
            json={"clinician": "Dr. Rao"},
            headers=headers,
        )
        assert res.status_code == 200
        assert res.json()["alert"]["status"] == "resolved"
