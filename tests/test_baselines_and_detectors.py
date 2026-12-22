from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.baseline_engine import BaselineEngine
from backend.config import load_config
from backend.detectors import AnomalyDetector
from backend.storage import RPMStorage
from shared.schemas import DataGapRecord, PoseContextFrame, TelemetryPacket
from simulator.injectors import InjectedEvent
from simulator.profiles import get_patient_profiles
from simulator.runner import CohortSimulator


def _pkt(
    patient_id: str,
    seq: int,
    hr: float = 70.0,
    spo2: float = 97.0,
    temp_c: float = 36.7,
    rr: float = 15.0,
    sbp: float = 122.0,
    state: str = "rest",
    rom: float = 10.0,
    quality: float = 1.0,
    fall: bool = False,
    fall_conf: float = 0.0,
) -> TelemetryPacket:
    return TelemetryPacket(
        device_id="w-01",
        patient_id=patient_id,
        seq=seq,
        timestamp=datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=seq * 2),
        hr=hr,
        spo2=spo2,
        temp_c=temp_c,
        rr=rr,
        systolic_bp=sbp,
        diastolic_bp=78.0,
        activity_level=0.8 if state == "exercise" else 0.1,
        signal_quality=quality,
        pose_context=PoseContextFrame(
            activity_state=state,  # type: ignore[arg-type]
            exercise_type="seated_knee_extension" if state == "exercise" else "none",
            rom_deg=rom,
            fall_detected=fall,
            fall_confidence=fall_conf,
        ),
    )


def test_warmup_and_deterioration_absorption_guard(tmp_path):
    cfg = load_config()
    storage = RPMStorage(tmp_path / "m3.db")
    base = BaselineEngine(storage, cfg)
    profile = get_patient_profiles()[0]  # Meera resting HR=71, SpO2=96.8
    storage.upsert_patient(profile)

    # Feed 20 clean rest packets for warm-up
    for seq in range(1, 21):
        bands = base.update(profile, _pkt(profile.patient_id, seq, hr=71.0 + (seq % 2 - 0.5)))

    assert "rest" in bands
    assert bands["rest"].warmed_up is True
    anchor_hr = bands["rest"].stats["hr"]["median"]
    assert 69.5 <= anchor_hr <= 72.5

    # Inject gradual deterioration (HR rising to 96, SpO2 slipping to 92.5)
    for step in range(21, 55):
        frac = (step - 20) / 34.0
        bands = base.update(
            profile,
            _pkt(
                profile.patient_id,
                step,
                hr=71.0 + 25.0 * frac,
                spo2=96.8 - 4.3 * frac,
                temp_c=36.7 + 0.9 * frac,
            ),
        )

    # Slow adaptation must NOT absorb clinical deterioration
    assert bands["rest"].stats["hr"]["ewma"] < anchor_hr + 6.0
    assert bands["rest"].stats["spo2"]["ewma"] > 95.5
    storage.close()


def test_activity_aware_vs_context_blind_and_clinical_rules(tmp_path):
    cfg = load_config()
    storage = RPMStorage(tmp_path / "det.db")
    base = BaselineEngine(storage, cfg)
    detector = AnomalyDetector(base, cfg)
    profiles = get_patient_profiles()
    meera = profiles[0]
    storage.upsert_patient(meera)

    # Warm up both rest and exercise regimes cleanly
    seq = 1
    for _ in range(20):
        pkt = _pkt(meera.patient_id, seq, hr=71.0, state="rest")
        bands = base.update(meera, pkt)
        detector.evaluate(meera, pkt, bands)
        seq += 1
    for _ in range(20):
        pkt = _pkt(meera.patient_id, seq, hr=124.0, sbp=150.0, state="exercise", rom=92.0)
        bands = base.update(meera, pkt)
        assert detector.evaluate(meera, pkt, bands) == []
        seq += 1

    # Normal exercise HR=126 must NOT trigger activity-aware alert, whereas context-blind fires
    ex_pkt = _pkt(meera.patient_id, seq, hr=126.0, state="exercise", rom=91.0)
    aware_hits = detector.evaluate(meera, ex_pkt, bands)
    blind_hits = detector.evaluate_context_blind(meera, ex_pkt, bands)
    assert aware_hits == []
    assert any(h.rule_key == "resting_tachycardia" for h in blind_hits)
    seq += 1

    # Same HR=126 while resting DOES trigger activity-aware resting_tachycardia with explanation
    for _ in range(3):
        rest_high = _pkt(meera.patient_id, seq, hr=126.0, state="rest")
        hits = detector.evaluate(meera, rest_high, bands)
        seq += 1
    assert any(h.rule_key == "resting_tachycardia" and h.activity_context == "rest" for h in hits)

    # Motion artifact (low signal_quality) must NOT trigger alarms
    artifact = _pkt(meera.patient_id, seq, hr=165.0, spo2=84.0, quality=0.2)
    assert detector.evaluate(meera, artifact, bands) == []
    seq += 1

    # Post-gap packet with clean vitals must NOT false alarm
    gap = DataGapRecord(
        patient_id=meera.patient_id,
        device_id="w-01",
        start_ts=artifact.timestamp,
        end_ts=artifact.timestamp + timedelta(seconds=30),
        duration_seconds=30.0,
        expected_seq_start=seq,
        expected_seq_end=seq + 5,
    )
    resumed = _pkt(meera.patient_id, seq + 6, hr=71.0, spo2=97.0, state="rest")
    assert detector.evaluate(meera, resumed, bands, gap_created=gap) == []
    storage.close()


def test_abnormal_hrr_rom_decline_fall_and_cusum_drift(tmp_path):
    cfg = load_config()
    storage = RPMStorage(tmp_path / "scenarios.db")
    base = BaselineEngine(storage, cfg)
    detector = AnomalyDetector(base, cfg)
    sim = CohortSimulator(seed=42)
    streams = sim.generate_stream(steps_per_patient=240, step_interval_sec=2.0)

    seen_rules = set()
    for p in sim.profiles:
        storage.upsert_patient(p)
        for tick in streams[p.patient_id]:
            if tick.is_offline:
                continue
            bands = base.update(p, tick.packet)
            for hit in detector.evaluate(p, tick.packet, bands):
                seen_rules.add((p.patient_id, hit.rule_key))

    assert ("patient-01", "resting_tachycardia") in seen_rules
    assert ("patient-02", "spo2_desaturation") in seen_rules
    assert ("patient-03", "abnormal_hr_recovery") in seen_rules
    assert ("patient-04", "rom_decline") in seen_rules
    assert ("patient-05", "cusum_drift") in seen_rules
    assert ("patient-07", "fever_onset") in seen_rules
    assert ("patient-09", "fall_detected") in seen_rules
    storage.close()
