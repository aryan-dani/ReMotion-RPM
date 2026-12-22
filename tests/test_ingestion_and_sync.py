from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import load_config
from edge_client.client import EdgeClient
from edge_client.local_buffer import LocalPacketBuffer
from shared.schemas import PoseContextFrame, TelemetryPacket


def _make_packet(
    seq: int,
    base_ts: datetime,
    patient_id: str = "patient-01",
    device_id: str = "watch-01",
    buffered: bool = False,
) -> TelemetryPacket:
    return TelemetryPacket(
        device_id=device_id,
        patient_id=patient_id,
        seq=seq,
        timestamp=base_ts + timedelta(seconds=seq * 2),
        hr=72.0 + (seq % 5),
        spo2=97.0,
        temp_c=36.7,
        rr=15.0,
        systolic_bp=122.0,
        diastolic_bp=78.0,
        activity_level=0.1,
        signal_quality=1.0,
        buffered_offline=buffered,
        pose_context=PoseContextFrame(activity_state="rest"),
    )


def test_auth_and_schema_validation(tmp_path):
    app = create_app(db_path=tmp_path / "rpm.db")
    token = load_config()["resolved_api_token"]
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/api/patients").status_code == 401
        assert client.get("/api/patients", headers={"Authorization": "Bearer wrong"}).status_code == 401
        ok = client.get("/api/patients", headers={"Authorization": f"Bearer {token}"})
        assert ok.status_code == 200
        assert len(ok.json()["patients"]) == 10

        bad_payload = {
            "device_id": "watch-01",
            "patient_id": "patient-01",
            "seq": 1,
            "hr": 500.0,  # out of bounds
            "spo2": 105.0,  # out of bounds
            "temp_c": 36.6,
            "rr": 14.0,
            "systolic_bp": 120.0,
            "diastolic_bp": 78.0,
            "activity_level": 0.1,
        }
        res = client.post(
            "/api/ingest/packet",
            json=bad_payload,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 422


def test_websocket_streaming_and_idempotency(tmp_path):
    app = create_app(db_path=tmp_path / "rpm.db")
    token = load_config()["resolved_api_token"]
    headers = {"Authorization": f"Bearer {token}"}
    base_ts = datetime(2026, 12, 18, 9, 0, 0, tzinfo=timezone.utc)

    with TestClient(app) as client:
        pkt1 = _make_packet(1, base_ts)
        pkt2 = _make_packet(2, base_ts)

        with client.websocket_connect(f"/ws/ingest?token={token}") as ws:
            ws.send_json(pkt1.model_dump(mode="json"))
            ack1 = ws.receive_json()
            assert ack1["ok"] is True
            assert ack1["inserted"] is True

            # Duplicate over WS
            ws.send_json(pkt1.model_dump(mode="json"))
            ack_dup = ws.receive_json()
            assert ack_dup["inserted"] is False

            ws.send_json(pkt2.model_dump(mode="json"))
            assert ws.receive_json()["inserted"] is True

        # Duplicate batch over REST
        batch_resp = client.post(
            "/api/ingest/batch",
            json={"packets": [pkt1.model_dump(mode="json"), pkt2.model_dump(mode="json")]},
            headers=headers,
        )
        assert batch_resp.status_code == 200
        body = batch_resp.json()
        assert body["inserted"] == 0
        assert body["duplicates"] == 2
        assert client.get("/health").json()["telemetry_rows"] == 2


def test_late_packets_and_edge_store_and_forward_sync(tmp_path):
    app = create_app(db_path=tmp_path / "rpm.db")
    token = load_config()["resolved_api_token"]
    headers = {"Authorization": f"Bearer {token}"}
    base_ts = datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)

    with TestClient(app) as client:
        buf = LocalPacketBuffer(tmp_path / "edge.db")

        def transport(packets):
            resp = client.post(
                "/api/ingest/batch",
                json={"packets": [p.model_dump(mode="json") for p in packets]},
                headers=headers,
            )
            assert resp.status_code == 200
            return resp.json()

        edge = EdgeClient(buf, transport_fn=transport)

        # Online packets 1..3
        for seq in (1, 2, 3):
            res = edge.emit(_make_packet(seq, base_ts))
            assert res.delivered == 1

        # Edge goes offline for packets 4..10 (14s outage > 8s gap threshold)
        edge.set_offline(True)
        for seq in range(4, 11):
            res = edge.emit(_make_packet(seq, base_ts, buffered=True))
            assert res.buffered == 1
        assert buf.size() == 7

        # Simulate packet 11 arriving via alternate path before replay (out-of-order scenario)
        pkt11 = _make_packet(11, base_ts)
        p11_ack = client.post(
            "/api/ingest/packet",
            json=pkt11.model_dump(mode="json"),
            headers=headers,
        ).json()
        assert p11_ack["gap_detected"] is True

        # Reconnect and flush edge buffer
        edge.set_offline(False)
        sync_res = edge.flush_buffered()
        assert sync_res.replayed == 7
        assert sync_res.duplicates == 0
        assert buf.size() == 0

        # Re-sending a duplicate buffered packet changes nothing
        dup_ack = client.post(
            "/api/ingest/packet",
            json=_make_packet(6, base_ts, buffered=True).model_dump(mode="json"),
            headers=headers,
        ).json()
        assert dup_ack["inserted"] is False

        detail = client.get("/api/patients/patient-01/detail", headers=headers).json()
        seqs = [p["seq"] for p in detail["telemetry"]]
        assert seqs == list(range(1, 12))
        assert len(detail["gaps"]) == 1
        assert detail["gaps"][0]["recovered_packets"] == 7
        buf.close()
