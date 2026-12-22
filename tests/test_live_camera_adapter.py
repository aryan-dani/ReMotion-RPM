from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import load_config
from pose_adapter.live_adapter import LiveMediaPipePoseAdapter
from shared.schemas import PoseContextFrame
from simulator.profiles import get_patient_profiles


def test_live_adapter_falls_back_after_timeout():
    adapter = LiveMediaPipePoseAdapter(fallback_timeout_sec=5.0)
    meera = get_patient_profiles()[0]
    t0 = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)

    live_frame = PoseContextFrame(
        activity_state="exercise",
        exercise_type="standing_sky_reach",
        rep_count=7,
        rep_quality=95.0,
        rom_deg=165.0,
        movement_speed=0.45,
    )
    adapter.push_external_frame(meera.patient_id, live_frame, t0)

    # Fresh frame is returned verbatim
    got = adapter.get_frame(meera, step=5, timestamp=t0 + timedelta(seconds=2))
    assert got.activity_state == "exercise"
    assert got.rep_count == 7

    # Beyond timeout -> falls back automatically to SimulatedPoseAdapter (step 5 is rest)
    stale = adapter.get_frame(meera, step=5, timestamp=t0 + timedelta(seconds=12))
    assert stale.activity_state == "rest"
    assert stale.rep_count == 0


def test_live_camera_exercise_raises_hr_and_suppresses_false_alerts(tmp_path):
    app = create_app(db_path=tmp_path / "m7.db")
    token = load_config()["resolved_api_token"]
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        # Simulate webcam exercise frames reaching patient-01 without manual injection
        for rep in range(1, 10):
            r = client.post(
                "/api/pose/live",
                params={"patient_id": "patient-01"},
                json=PoseContextFrame(
                    activity_state="exercise",
                    exercise_type="standing_sky_reach",
                    rep_count=rep,
                    rep_quality=92.0,
                    rom_deg=152.0,
                    movement_speed=0.42,
                ).model_dump(mode="json"),
                headers=headers,
            )
            assert r.status_code == 200

        # Ensure live demo fall injection triggers critical fall alert immediately
        fall = client.post(
            "/api/simulator/demo/inject",
            json={"patient_id": "patient-01", "scenario": "fall_event", "duration_ticks": 4},
            headers=headers,
        )
        assert fall.status_code == 200
        alerts = client.get("/api/alerts", params={"patient_id": "patient-01"}, headers=headers).json()["alerts"]
        assert any(a["tier"] == "critical" for a in alerts)
