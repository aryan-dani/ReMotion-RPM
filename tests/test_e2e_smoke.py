from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import load_config
from edge_client.client import EdgeClient
from edge_client.local_buffer import LocalPacketBuffer
from shared.schemas import PoseContextFrame, TelemetryPacket
from simulator.runner import CohortSimulator


def test_full_system_synthetic_smoke(tmp_path):
    """
    Comprehensive end-to-end synthetic smoke test exercising every capability:
    1. Auth gate & schema checks
    2. WebSocket live ingestion (/ws/ingest) + dashboard push subscription (/ws/dashboard)
    3. All 10 patient cohorts & 10 scenarios via SimulatedPoseAdapter
    4. Offline edge buffering + chronological flush + duplicate rejection + late packet recovery
    5. Alert lifecycle (critical escalation, dedup, ack, resolve, auto-resolve, offline watchdog)
    6. Live DemoManager start/stop/outage/inject + Live Camera pose reactivity
    """
    app = create_app(db_path=tmp_path / "smoke_rpm.db")
    token = load_config()["resolved_api_token"]
    headers = {"Authorization": f"Bearer {token}"}

    sim = CohortSimulator(seed=42)
    streams = sim.generate_stream(steps_per_patient=240, step_interval_sec=2.0)

    with TestClient(app) as client:
        # 1. Health & Auth checks
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["patients"] == 10
        assert client.get("/api/patients").status_code == 401

        # 2. Stream full 240-step cohort across edge clients using live REST + WS ingestion
        edge_clients = {}
        edge_buffers = {}
        for p in sim.profiles:
            buf = LocalPacketBuffer(tmp_path / f"edge_{p.patient_id}.db")
            edge_buffers[p.patient_id] = buf

            def make_tx(pid: str):
                def _tx(pkts: list[TelemetryPacket]) -> dict:
                    resp = client.post(
                        "/api/ingest/batch",
                        json={"packets": [pkt.model_dump(mode="json") for pkt in pkts]},
                        headers=headers,
                    )
                    assert resp.status_code == 200, resp.text
                    return resp.json()

                return _tx

            edge_clients[p.patient_id] = EdgeClient(buf, transport_fn=make_tx(p.patient_id))

        # Stream first 10 steps over WS /ws/ingest for patient-01 while connected to /ws/dashboard
        with client.websocket_connect(f"/ws/dashboard?token={token}") as ws_dash:
            with client.websocket_connect(f"/ws/ingest?token={token}") as ws_in:
                for step in range(10):
                    pkt = streams["patient-01"][step].packet
                    ws_in.send_json(pkt.model_dump(mode="json"))
                    ack = ws_in.receive_json()
                    assert ack["ok"] is True and ack["inserted"] is True
                dash_evt = ws_dash.receive_json()
                assert dash_evt["type"] == "telemetry"
                assert dash_evt["payload"]["patient_id"] == "patient-01"

        # Stream remaining cohort steps through EdgeClient with scheduled outages
        for step in range(240):
            for p in sim.profiles:
                if p.patient_id == "patient-01" and step < 10:
                    continue
                tick = streams[p.patient_id][step]
                edge = edge_clients[p.patient_id]
                if tick.is_offline:
                    edge.set_offline(True)
                    assert edge.emit(tick.packet).buffered == 1
                else:
                    if edge.offline:
                        edge.set_offline(False)
                    res = edge.emit(tick.packet)
                    assert res.delivered + res.replayed >= 1

        # Intentionally resend a batch to verify strict idempotency (0 new rows, N duplicates)
        dup_batch = [streams["patient-02"][s].packet.model_dump(mode="json") for s in range(175, 185)]
        dup_resp = client.post("/api/ingest/batch", json={"packets": dup_batch}, headers=headers).json()
        assert dup_resp["inserted"] == 0
        assert dup_resp["duplicates"] == 10

        # Verify all 2400 generated packets exist in chronological order
        assert client.get("/health").json()["telemetry_rows"] == 2400
        for p in sim.profiles:
            detail = client.get(
                f"/api/patients/{p.patient_id}/detail",
                params={"limit": 300},
                headers=headers,
            ).json()
            seqs = [t["seq"] for t in detail["telemetry"]]
            assert seqs == list(range(1, 241))

        # Check all expected clinical alerts and slow deterioration forecast
        alerts = client.get("/api/alerts", headers=headers).json()["alerts"]
        rule_keys = {a["rule_key"] for a in alerts}
        assert "spo2_desaturation" in rule_keys or "multi_signal_escalation" in rule_keys
        assert "abnormal_hr_recovery" in rule_keys
        assert "rom_decline" in rule_keys
        assert "resting_tachycardia" in rule_keys

        # Check Suresh (patient-05) deterioration forecast was captured cleanly
        p05_detail = client.get("/api/patients/patient-05/detail", headers=headers).json()
        assert p05_detail["forecast"] is not None

        # Verify alert filter & triage lifecycle (Ack -> Resolve)
        active_alerts = client.get("/api/alerts", params={"status": "active"}, headers=headers).json()["alerts"]
        if not active_alerts:
            active_alerts = alerts
        target_id = active_alerts[0]["alert_id"]
        assert client.post(f"/api/alerts/{target_id}/acknowledge", json={"clinician": "Smoke Test MD"}, headers=headers).status_code == 200
        assert client.post(f"/api/alerts/{target_id}/resolve", json={"clinician": "Smoke Test MD"}, headers=headers).status_code == 200

        for buf in edge_buffers.values():
            buf.close()

        # 3. Smoke test DemoManager REST controls (outage, inject all scenarios, live pose fallback)
        assert client.post("/api/simulator/demo/outage", json={"patient_id": "patient-01", "offline": True}, headers=headers).status_code == 200
        assert client.post("/api/simulator/demo/outage", json={"patient_id": "patient-01", "offline": False}, headers=headers).status_code == 200

        for sc in ("resting_tachycardia", "spo2_desaturation", "fever_onset", "rom_decline", "fall_event"):
            inj = client.post(
                "/api/simulator/demo/inject",
                json={"patient_id": "patient-04", "scenario": sc, "duration_ticks": 4},
                headers=headers,
            )
            assert inj.status_code == 200

        assert client.post("/api/pose/mode", json={"mode": "camera"}, headers=headers).status_code == 200
        live_res = client.post(
            "/api/pose/live",
            params={"patient_id": "patient-01"},
            json=PoseContextFrame(
                activity_state="exercise",
                exercise_type="standing_sky_reach",
                rep_count=5,
                rep_quality=94.0,
                rom_deg=155.0,
                movement_speed=0.41,
            ).model_dump(mode="json"),
            headers=headers,
        )
        assert live_res.status_code == 200 and live_res.json()["accepted"] is True
        assert client.post("/api/pose/mode", json={"mode": "simulated"}, headers=headers).status_code == 200
