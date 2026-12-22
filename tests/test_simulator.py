from __future__ import annotations

from datetime import datetime, timezone

import pytest

from pose_adapter import LiveMediaPipePoseAdapter, SimulatedPoseAdapter
from shared.schemas import PoseContextFrame, TelemetryPacket
from simulator.profiles import get_patient_profiles
from simulator.runner import CohortSimulator


def test_ten_deterministic_profiles_and_seeded_stream():
    profiles = get_patient_profiles()
    assert len(profiles) == 10
    assert sum(1 for p in profiles if p.is_live_demo_patient) == 1

    sim_a = CohortSimulator(seed=42)
    sim_b = CohortSimulator(seed=42)
    stream_a = sim_a.generate_stream(steps_per_patient=210)
    stream_b = sim_b.generate_stream(steps_per_patient=210)

    assert len(stream_a) == 10
    assert stream_a["patient-01"][60].packet.model_dump() == stream_b["patient-01"][60].packet.model_dump()


def test_activity_routine_varies_pose_context_and_hr():
    sim = CohortSimulator(seed=7, schedule=[])
    stream = sim.generate_stream(steps_per_patient=90)["patient-01"]

    rest_hrs = [t.packet.hr for t in stream[5:20]]
    ex_hrs = [t.packet.hr for t in stream[56:76]]
    assert all(t.packet.pose_context.activity_state == "rest" for t in stream[5:20])
    assert all(t.packet.pose_context.activity_state == "exercise" for t in stream[52:78])
    assert sum(ex_hrs) / len(ex_hrs) > (sum(rest_hrs) / len(rest_hrs)) + 25.0


def test_live_pose_adapter_accepts_mediapipe_frames_and_falls_back():
    profile = get_patient_profiles()[0]
    live = LiveMediaPipePoseAdapter(fallback_timeout_sec=5.0)
    now = datetime(2026, 12, 18, 12, 0, 10, tzinfo=timezone.utc)

    # Without external frame, cleanly falls back to SimulatedPoseAdapter
    fallback_frame = live.get_frame(profile, step=55, timestamp=now)
    sim_frame = SimulatedPoseAdapter().get_frame(profile, step=55, timestamp=now)
    assert fallback_frame.activity_state == sim_frame.activity_state

    # Inject external browser/MediaPipe frame
    custom = PoseContextFrame(
        activity_state="exercise",
        exercise_type="supported_squat",
        rep_count=12,
        rep_quality=96.0,
        rom_deg=104.0,
        movement_speed=0.31,
    )
    live.push_external_frame(profile.patient_id, custom, now)
    assert live.get_frame(profile, step=5, timestamp=now).rep_count == 12
    # Expired timeout reverts cleanly
    later = datetime(2026, 12, 18, 12, 0, 20, tzinfo=timezone.utc)
    assert live.get_frame(profile, step=5, timestamp=later).activity_state == "rest"


def test_injectors_cover_all_scenarios_with_ground_truth():
    sim = CohortSimulator(seed=42)
    stream = sim.generate_stream(steps_per_patient=240)
    found = set()
    offline_ticks = 0
    for ticks in stream.values():
        for t in ticks:
            found.update(t.ground_truth_labels)
            if t.is_offline:
                offline_ticks += 1
            if t.is_artifact:
                assert t.packet.signal_quality < 0.5
            if t.is_sensor_dropout:
                assert t.packet.signal_quality == 0.0

    for expected in (
        "spo2_desaturation",
        "resting_tachycardia",
        "fever_onset",
        "slow_multiday_deterioration",
        "abnormal_hr_recovery",
        "rom_decline",
        "fall_event",
    ):
        assert expected in found
    assert offline_ticks >= 30


def test_telemetry_schema_rejects_invalid_ranges():
    with pytest.raises(Exception):
        TelemetryPacket(
            device_id="w1",
            patient_id="p1",
            seq=1,
            hr=310.0,  # out of bounds
            spo2=98.0,
            temp_c=36.8,
            rr=16.0,
            systolic_bp=120.0,
            diastolic_bp=80.0,
            activity_level=0.1,
        )
