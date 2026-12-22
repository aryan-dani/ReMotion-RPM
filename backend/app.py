from __future__ import annotations

import asyncio
import csv
import io
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel, Field

from shared.schemas import PoseContextFrame, TelemetryPacket
from simulator.injectors import ScenarioType

from .auth import require_api_token, verify_ws_token
from .config import load_config
from .demo_manager import DemoManager, PoseMode
from .logging_config import get_logger
from .pipeline import ConnectionHub, RPMPipeline
from .storage import RPMStorage

logger = get_logger("remotion.app")


class BatchIngestRequest(BaseModel):
    packets: List[TelemetryPacket] = Field(min_length=1, max_length=2000)


class PacketAckResponse(BaseModel):
    inserted: bool
    late_arrival: bool
    gap_detected: bool
    alerts_triggered: int


class BatchAckResponse(BaseModel):
    received: int
    inserted: int
    duplicates: int
    late_packets: int
    gaps_detected: int
    alerts_triggered: int


class AlertActionRequest(BaseModel):
    clinician: str = Field(default="Clinician", min_length=1, max_length=80)
    note: Optional[str] = Field(default=None, max_length=280)


class DemoStartRequest(BaseModel):
    speed: float = Field(default=1.0, ge=0.25, le=10.0)
    reset: bool = True
    prewarm: bool = True


class OutageToggleRequest(BaseModel):
    patient_id: str
    offline: bool


class ScenarioInjectRequest(BaseModel):
    patient_id: str = "patient-01"
    scenario: ScenarioType
    duration_ticks: int = Field(default=8, ge=2, le=40)


class PoseModeRequest(BaseModel):
    mode: PoseMode


class DemoSpeedRequest(BaseModel):
    speed: float = Field(ge=0.25, le=10.0)


def create_app(db_path: Optional[str | Path] = None) -> FastAPI:
    cfg = load_config()
    resolved_db = Path(db_path) if db_path is not None else Path(cfg["storage"]["sqlite_path"])
    gap_threshold = float(cfg["detectors"]["gap_suppression_sec"])

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        storage = RPMStorage(resolved_db, gap_threshold_sec=gap_threshold)
        hub = ConnectionHub()
        pipeline = RPMPipeline(storage=storage, cfg=cfg, hub=hub, enable_ml_engines=True)
        pipeline.seed_default_profiles()
        demo = DemoManager(pipeline=pipeline, buffer_dir=resolved_db.parent / "edge_demo")
        application.state.storage = storage
        application.state.pipeline = pipeline
        application.state.hub = hub
        application.state.demo = demo
        logger.info("backend_started", extra={"extra_fields": {"db_path": str(resolved_db)}})
        try:
            yield
        finally:
            await demo.stop()
            demo.close()
            storage.close()
            logger.info("backend_stopped")

    application = FastAPI(
        title="ReMotion-RPM Activity-Aware Remote Patient Monitoring API",
        version="0.2.0",
        description="Decision-support telemetry ingestion, baseline modeling, anomaly detection, and trend forecasting API.",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg["resolved_cors_origins"],
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    def _pipeline() -> RPMPipeline:
        return application.state.pipeline

    def _storage() -> RPMStorage:
        return application.state.storage

    def _demo() -> DemoManager:
        return application.state.demo

    @application.get("/health")
    def health() -> Dict[str, Any]:
        storage = _storage()
        return {
            "status": "ok",
            "patients": len(storage.list_patients()),
            "telemetry_rows": storage.count_telemetry(),
            "notice": "Decision support only, not a medical diagnosis.",
        }

    @application.post("/api/ingest/packet", response_model=PacketAckResponse)
    async def ingest_packet(
        packet: TelemetryPacket,
        _token: str = Depends(require_api_token),
    ) -> PacketAckResponse:
        pipeline = _pipeline()
        outcome = pipeline.process_packet(packet)
        if outcome.inserted:
            await pipeline.notify_dashboard(
                "telemetry",
                {
                    "patient_id": packet.patient_id,
                    "packet": packet.model_dump(mode="json"),
                    "alerts": [a.model_dump(mode="json") for a in outcome.alerts_updated],
                },
            )
        return PacketAckResponse(
            inserted=outcome.inserted,
            late_arrival=outcome.late_arrival,
            gap_detected=outcome.gap_created is not None,
            alerts_triggered=len(outcome.alerts_updated),
        )

    @application.post("/api/ingest/batch", response_model=BatchAckResponse)
    async def ingest_batch(
        payload: BatchIngestRequest,
        _token: str = Depends(require_api_token),
    ) -> BatchAckResponse:
        pipeline = _pipeline()
        outcome = pipeline.process_batch(payload.packets)
        if outcome.inserted > 0:
            await pipeline.notify_dashboard(
                "batch_synced",
                {
                    "inserted": outcome.inserted,
                    "duplicates": outcome.duplicates,
                    "late_packets": outcome.late_packets,
                },
            )
        return BatchAckResponse(
            received=outcome.received,
            inserted=outcome.inserted,
            duplicates=outcome.duplicates,
            late_packets=outcome.late_packets,
            gaps_detected=outcome.gaps_detected,
            alerts_triggered=outcome.alerts_triggered,
        )

    @application.websocket("/ws/ingest")
    async def ws_ingest(ws: WebSocket, token: Optional[str] = Query(default=None)) -> None:
        if not verify_ws_token(token):
            await ws.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        await ws.accept()
        pipeline = _pipeline()
        try:
            while True:
                data = await ws.receive_json()
                if isinstance(data, dict) and "packets" in data:
                    req = BatchIngestRequest.model_validate(data)
                    out = pipeline.process_batch(req.packets)
                    await ws.send_json(
                        {
                            "ok": True,
                            "received": out.received,
                            "inserted": out.inserted,
                            "duplicates": out.duplicates,
                            "late_packets": out.late_packets,
                        }
                    )
                else:
                    pkt = TelemetryPacket.model_validate(data)
                    out = pipeline.process_packet(pkt)
                    if out.inserted:
                        await pipeline.notify_dashboard(
                            "telemetry",
                            {"patient_id": pkt.patient_id, "packet": pkt.model_dump(mode="json")},
                        )
                    await ws.send_json(
                        {
                            "ok": True,
                            "inserted": out.inserted,
                            "late_arrival": out.late_arrival,
                            "gap_detected": out.gap_created is not None,
                        }
                    )
        except WebSocketDisconnect:
            return
        except Exception as exc:
            logger.warning("ws_ingest_error", extra={"extra_fields": {"error": str(exc)}})
            try:
                await ws.send_json({"ok": False, "error": str(exc)})
                await ws.close(code=status.WS_1003_UNSUPPORTED_DATA)
            except Exception:
                pass

    @application.websocket("/ws/dashboard")
    async def ws_dashboard(ws: WebSocket, token: Optional[str] = Query(default=None)) -> None:
        if not verify_ws_token(token):
            await ws.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        hub: ConnectionHub = application.state.hub
        await hub.connect(ws)
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            await hub.disconnect(ws)

    @application.get("/api/patients")
    def list_patients(_token: str = Depends(require_api_token)) -> Dict[str, Any]:
        storage = _storage()
        demo = _demo()
        patients = storage.list_patients()
        summaries: List[Dict[str, Any]] = []
        all_alerts = storage.list_alerts(limit=300)

        for p in patients:
            recent = storage.get_telemetry(p.patient_id, limit=1)
            latest = recent[-1] if recent else None
            p_alerts = [
                a for a in all_alerts if a.patient_id == p.patient_id and a.status in ("active", "acknowledged")
            ]
            max_risk = max((a.risk_score for a in p_alerts), default=0)
            forecast = storage.get_forecast(p.patient_id)
            if forecast and max_risk < forecast.early_warning_score:
                max_risk = forecast.early_warning_score
            edge_client = demo._edge_clients.get(p.patient_id)
            is_offline = bool(edge_client and edge_client.offline) or (
                p.patient_id in _pipeline().last_demo_stats.get("offline_patients", [])
            )
            buffered_count = edge_client.buffer.size() if edge_client else 0
            news2_val = None
            if latest is not None and _pipeline().detector is not None:
                news2_val = _pipeline().detector.compute_news2_reference(latest)
            summaries.append(
                {
                    "profile": p.model_dump(mode="json"),
                    "latest_packet": latest.model_dump(mode="json") if latest else None,
                    "risk_score": max_risk,
                    "news2_reference_score": news2_val,
                    "active_alert_count": len(p_alerts),
                    "highest_tier": (
                        "critical"
                        if any(a.tier == "critical" for a in p_alerts)
                        else ("warning" if any(a.tier == "warning" for a in p_alerts) else ("info" if p_alerts else None))
                    ),
                    "offline": is_offline,
                    "buffered_packets": buffered_count,
                    "device_status": {
                        "source": latest.source if latest else "simulated",
                        "battery_pct": latest.battery_pct if latest else None,
                        "rssi_dbm": latest.rssi_dbm if latest else None,
                        "firmware_version": latest.firmware_version if latest else None,
                        "sensor_health": latest.sensor_health.model_dump(mode="json") if latest else None,
                        "offline": is_offline,
                        "buffered_packets": buffered_count,
                        "demo_timeout_s": cfg["alerts"]["device_offline_timeout_s"],
                        "recommended_home_timeout_s": cfg["alerts"]["recommended_home_offline_timeout_s"],
                    },
                    "forecast": forecast.model_dump(mode="json") if forecast else None,
                    "baselines": {
                        k: v.model_dump(mode="json") for k, v in storage.get_baselines(p.patient_id).items()
                    },
                }
            )
        summaries.sort(key=lambda item: (-item["risk_score"], item["profile"]["patient_id"]))
        return {"patients": summaries, "demo_stats": _pipeline().last_demo_stats}

    @application.get("/api/patients/{patient_id}/detail")
    def get_patient_detail(
        patient_id: str,
        limit: int = Query(default=160, ge=10, le=1000),
        _token: str = Depends(require_api_token),
    ) -> Dict[str, Any]:
        storage = _storage()
        profile = storage.get_patient(patient_id)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"Unknown patient_id: {patient_id}")
        telemetry = storage.get_telemetry(patient_id, limit=limit)
        baselines = storage.get_baselines(patient_id)
        alerts = storage.list_alerts(patient_id=patient_id, limit=100)
        gaps = storage.get_gaps(patient_id=patient_id, limit=30)
        forecast = storage.get_forecast(patient_id)
        latest = telemetry[-1] if telemetry else None
        news2_val = (
            _pipeline().detector.compute_news2_reference(latest)
            if (latest is not None and _pipeline().detector is not None)
            else None
        )
        edge_client = _demo()._edge_clients.get(patient_id)
        is_offline = bool(edge_client and edge_client.offline) or (
            patient_id in _pipeline().last_demo_stats.get("offline_patients", [])
        )
        return {
            "profile": profile.model_dump(mode="json"),
            "telemetry": [t.model_dump(mode="json") for t in telemetry],
            "baselines": {k: v.model_dump(mode="json") for k, v in baselines.items()},
            "alerts": [a.model_dump(mode="json") for a in alerts],
            "gaps": [g.model_dump(mode="json") for g in gaps],
            "forecast": forecast.model_dump(mode="json") if forecast else None,
            "news2_reference_score": news2_val,
            "device_status": {
                "source": latest.source if latest else "simulated",
                "battery_pct": latest.battery_pct if latest else None,
                "rssi_dbm": latest.rssi_dbm if latest else None,
                "firmware_version": latest.firmware_version if latest else None,
                "sensor_health": latest.sensor_health.model_dump(mode="json") if latest else None,
                "offline": is_offline,
                "buffered_packets": edge_client.buffer.size() if edge_client else 0,
                "demo_timeout_s": cfg["alerts"]["device_offline_timeout_s"],
                "recommended_home_timeout_s": cfg["alerts"]["recommended_home_offline_timeout_s"],
            },
        }

    @application.get("/api/patients/{patient_id}/export")
    def export_patient_summary(
        patient_id: str,
        fmt: Literal["json", "csv"] = Query(default="json", alias="format"),
        limit: int = Query(default=240, ge=10, le=1000),
        _token: str = Depends(require_api_token),
    ) -> Response:
        storage = _storage()
        profile = storage.get_patient(patient_id)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"Unknown patient_id: {patient_id}")
        telemetry = storage.get_telemetry(patient_id, limit=limit)
        alerts = storage.list_alerts(patient_id=patient_id, limit=150)
        gaps = storage.get_gaps(patient_id=patient_id, limit=50)
        forecast = storage.get_forecast(patient_id)

        if fmt == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(
                [
                    "seq",
                    "timestamp",
                    "source",
                    "activity_state",
                    "exercise_type",
                    "hr",
                    "spo2",
                    "temp_c",
                    "rr",
                    "systolic_bp",
                    "diastolic_bp",
                    "rom_deg",
                    "rep_count",
                    "rep_quality",
                    "signal_quality",
                    "battery_pct",
                    "rssi_dbm",
                    "bp_source",
                    "buffered_offline",
                ]
            )
            for t in telemetry:
                writer.writerow(
                    [
                        t.seq,
                        t.timestamp.isoformat(),
                        t.source,
                        t.pose_context.activity_state,
                        t.pose_context.exercise_type,
                        t.hr,
                        t.spo2,
                        t.temp_c,
                        t.rr,
                        t.systolic_bp,
                        t.diastolic_bp,
                        t.pose_context.rom_deg,
                        t.pose_context.rep_count,
                        t.pose_context.rep_quality,
                        t.signal_quality,
                        t.battery_pct if t.battery_pct is not None else "",
                        t.rssi_dbm if t.rssi_dbm is not None else "",
                        t.sensor_health.bp_source,
                        t.buffered_offline,
                    ]
                )
            return Response(
                content=buf.getvalue(),
                media_type="text/csv",
                headers={
                    "Content-Disposition": f'attachment; filename="{patient_id}_shift_summary.csv"'
                },
            )

        payload = {
            "notice": "Decision support only, not a diagnosis. Synthetic prototype data.",
            "profile": profile.model_dump(mode="json"),
            "forecast": forecast.model_dump(mode="json") if forecast else None,
            "telemetry_count": len(telemetry),
            "latest_telemetry": telemetry[-1].model_dump(mode="json") if telemetry else None,
            "alerts": [a.model_dump(mode="json") for a in alerts],
            "gaps": [g.model_dump(mode="json") for g in gaps],
        }
        return Response(
            content=json.dumps(payload, indent=2),
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="{patient_id}_shift_summary.json"'
            },
        )

    @application.get("/api/alerts")
    def get_alerts(
        patient_id: Optional[str] = Query(default=None),
        status_filter: Optional[str] = Query(default=None, alias="status"),
        tier: Optional[str] = Query(default=None),
        _token: str = Depends(require_api_token),
    ) -> Dict[str, Any]:
        storage = _storage()
        alerts = storage.list_alerts(patient_id=patient_id, limit=250)
        if status_filter:
            alerts = [a for a in alerts if a.status == status_filter]
        if tier:
            alerts = [a for a in alerts if a.tier == tier]
        tier_rank = {"critical": 0, "warning": 1, "info": 2}
        alerts.sort(
            key=lambda a: (
                0 if a.status == "active" else (1 if a.status == "acknowledged" else 2),
                tier_rank.get(a.tier, 3),
                -a.risk_score,
                -a.updated_at.timestamp(),
            )
        )
        return {"alerts": [a.model_dump(mode="json") for a in alerts]}

    @application.post("/api/alerts/{alert_id}/acknowledge")
    async def acknowledge_alert(
        alert_id: str,
        body: AlertActionRequest = AlertActionRequest(),
        _token: str = Depends(require_api_token),
    ) -> Dict[str, Any]:
        engine = _pipeline().alert_engine
        if engine is None:
            raise HTTPException(status_code=503, detail="Alert engine unavailable")
        updated = engine.acknowledge(alert_id, clinician=body.clinician)
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Unknown alert_id: {alert_id}")
        await _pipeline().notify_dashboard("alert_updated", updated.model_dump(mode="json"))
        return {"alert": updated.model_dump(mode="json")}

    @application.post("/api/alerts/{alert_id}/resolve")
    async def resolve_alert(
        alert_id: str,
        body: AlertActionRequest = AlertActionRequest(),
        _token: str = Depends(require_api_token),
    ) -> Dict[str, Any]:
        engine = _pipeline().alert_engine
        if engine is None:
            raise HTTPException(status_code=503, detail="Alert engine unavailable")
        updated = engine.resolve(alert_id, clinician=body.clinician, note=body.note)
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Unknown alert_id: {alert_id}")
        await _pipeline().notify_dashboard("alert_updated", updated.model_dump(mode="json"))
        return {"alert": updated.model_dump(mode="json")}

    @application.post("/api/simulator/demo/start")
    async def start_demo(
        body: DemoStartRequest = DemoStartRequest(),
        _token: str = Depends(require_api_token),
    ) -> Dict[str, Any]:
        stats = await _demo().start(speed=body.speed, reset=body.reset, prewarm=body.prewarm)
        await _pipeline().notify_dashboard("demo_started", stats)
        return {"demo_stats": stats}

    @application.post("/api/simulator/demo/stop")
    async def stop_demo(_token: str = Depends(require_api_token)) -> Dict[str, Any]:
        stats = await _demo().stop()
        await _pipeline().notify_dashboard("demo_stopped", stats)
        return {"demo_stats": stats}

    @application.post("/api/simulator/demo/speed")
    async def set_demo_speed(
        body: DemoSpeedRequest,
        _token: str = Depends(require_api_token),
    ) -> Dict[str, Any]:
        stats = _demo().set_speed(body.speed)
        await _pipeline().notify_dashboard("demo_speed", stats)
        return {"demo_stats": stats}

    @application.post("/api/simulator/demo/outage")
    async def toggle_outage(
        body: OutageToggleRequest,
        _token: str = Depends(require_api_token),
    ) -> Dict[str, Any]:
        res = await asyncio.to_thread(_demo().set_outage, body.patient_id, body.offline)
        await _pipeline().notify_dashboard("outage_toggled", res)
        return res

    @application.post("/api/simulator/demo/inject")
    async def inject_scenario(
        body: ScenarioInjectRequest,
        _token: str = Depends(require_api_token),
    ) -> Dict[str, Any]:
        res = await asyncio.to_thread(
            _demo().inject_scenario,
            body.patient_id,
            body.scenario,
            body.duration_ticks,
        )
        await _pipeline().notify_dashboard("scenario_injected", res)
        return res

    @application.post("/api/pose/mode")
    async def set_pose_mode(
        body: PoseModeRequest,
        _token: str = Depends(require_api_token),
    ) -> Dict[str, Any]:
        res = _demo().set_pose_mode(body.mode)
        await _pipeline().notify_dashboard("pose_mode_changed", res)
        return res

    @application.post("/api/pose/live")
    async def push_live_pose(
        frame: PoseContextFrame,
        patient_id: str = Query(default="patient-01"),
        _token: str = Depends(require_api_token),
    ) -> Dict[str, Any]:
        res = await asyncio.to_thread(_demo().ingest_live_camera_pose, frame, patient_id)
        if res.get("emitted_telemetry"):
            await _pipeline().notify_dashboard("live_pose_tick", res)
        return res

    return application


app = create_app()
