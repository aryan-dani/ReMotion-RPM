from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from shared.schemas import (
    AlertRecord,
    BaselineBand,
    DataGapRecord,
    DetectionExplanation,
    ForecastResult,
    PatientProfile,
    TelemetryPacket,
)
from simulator.profiles import get_patient_profiles

from .alert_engine import AlertEngine
from .baseline_engine import BaselineEngine
from .config import load_config
from .detectors import AnomalyDetector
from .forecaster import TrendForecaster
from .logging_config import get_logger
from .storage import RPMStorage

logger = get_logger("remotion.pipeline")


@dataclass
class PacketProcessOutcome:
    inserted: bool
    late_arrival: bool
    gap_created: Optional[DataGapRecord] = None
    detections: List[DetectionExplanation] = field(default_factory=list)
    alerts_updated: List[AlertRecord] = field(default_factory=list)
    forecast: Optional[ForecastResult] = None
    context_blind_hits: int = 0


@dataclass
class BatchProcessOutcome:
    received: int
    inserted: int
    duplicates: int
    late_packets: int
    gaps_detected: int
    alerts_triggered: int


class ConnectionHub:
    """Async broadcaster pushing live telemetry, alerts, and gap updates to dashboard sockets."""

    def __init__(self) -> None:
        self._clients: set[Any] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: Any) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)

    async def disconnect(self, ws: Any) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def broadcast(self, message: Dict[str, Any]) -> None:
        async with self._lock:
            clients = list(self._clients)
        if not clients:
            return
        stale = []
        for ws in clients:
            try:
                await ws.send_json(message)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)


class RPMPipeline:
    """
    Core ingestion pipeline wiring storage, activity-conditioned baseline modeling,
    anomaly detectors, Holt trend forecaster, alert prioritization, and dashboard notifications.
    """

    def __init__(
        self,
        storage: RPMStorage,
        cfg: Optional[Dict[str, Any]] = None,
        hub: Optional[ConnectionHub] = None,
        enable_ml_engines: bool = True,
    ) -> None:
        self.storage = storage
        self.cfg = cfg or load_config()
        self.hub = hub or ConnectionHub()

        if enable_ml_engines:
            self.baseline_engine: Optional[BaselineEngine] = BaselineEngine(storage, self.cfg)
            self.detector: Optional[AnomalyDetector] = AnomalyDetector(self.baseline_engine, self.cfg)
            self.forecaster: Optional[TrendForecaster] = TrendForecaster(self.baseline_engine, self.cfg)
            self.alert_engine: Optional[AlertEngine] = AlertEngine(storage, self.cfg)
        else:
            self.baseline_engine = None
            self.detector = None
            self.forecaster = None
            self.alert_engine = None

        self.last_demo_stats: Dict[str, Any] = {
            "running": False,
            "step": 0,
            "total_steps": 240,
            "speed": 1.0,
            "sim_time": None,
            "offline_patients": [],
            "context_blind_false_alerts": 0,
            "activity_aware_suppressed": 0,
            "live_pose_mode": "simulated",
        }

    def reset_runtime_state(self) -> None:
        self.storage.clear_runtime_data()
        if self.cfg:
            self.baseline_engine = BaselineEngine(self.storage, self.cfg)
            self.detector = AnomalyDetector(self.baseline_engine, self.cfg)
            self.forecaster = TrendForecaster(self.baseline_engine, self.cfg)
            self.alert_engine = AlertEngine(self.storage, self.cfg)
        self.last_demo_stats["step"] = 0
        self.last_demo_stats["context_blind_false_alerts"] = 0
        self.last_demo_stats["activity_aware_suppressed"] = 0
        self.last_demo_stats["offline_patients"] = []

    def seed_default_profiles(self) -> None:
        for profile in get_patient_profiles():
            self.storage.upsert_patient(profile)

    def _ensure_profile(self, packet: TelemetryPacket) -> PatientProfile:
        profile = self.storage.get_patient(packet.patient_id)
        if profile is not None:
            return profile
        fallback = PatientProfile(
            patient_id=packet.patient_id,
            device_id=packet.device_id,
            name=f"Patient {packet.patient_id}",
            age=60,
            condition="Remote Monitoring",
            resting_hr=72.0,
            exercise_hr_peak=128.0,
            resting_spo2=97.0,
            resting_temp_c=36.7,
            resting_rr=15.0,
            resting_sbp=122.0,
            resting_dbp=78.0,
            target_rom_deg=90.0,
            primary_exercise="seated_knee_extension",
        )
        self.storage.upsert_patient(fallback)
        return fallback

    def process_packet(
        self, packet: TelemetryPacket, run_forecast: bool = True
    ) -> PacketProcessOutcome:
        profile = self._ensure_profile(packet)
        inserted, late_arrival, gap_created = self.storage.insert_telemetry(packet)
        if not inserted:
            return PacketProcessOutcome(inserted=False, late_arrival=late_arrival, gap_created=None)

        detections: List[DetectionExplanation] = []
        alerts_updated: List[AlertRecord] = []
        forecast: Optional[ForecastResult] = None
        blind_hits_count = 0

        if self.baseline_engine is not None and not late_arrival:
            bands = self.baseline_engine.update(profile, packet)
        elif self.baseline_engine is not None:
            bands = self.baseline_engine.get_bands(profile.patient_id)
        else:
            bands = self.storage.get_baselines(profile.patient_id)

        if self.detector is not None and not late_arrival:
            detections = self.detector.evaluate(
                profile=profile,
                packet=packet,
                baselines=bands,
                gap_created=gap_created,
            )
            if packet.signal_quality >= float(self.cfg["baselines"]["min_signal_quality"]):
                from .detectors import MAINTENANCE_RULES

                clinical_dets = [d for d in detections if d.rule_key not in MAINTENANCE_RULES]
                blind = self.detector.evaluate_context_blind(profile, packet, bands)
                blind_hits_count = len(blind)
                if (
                    packet.pose_context.activity_state in ("walking", "exercise")
                    and len(clinical_dets) == 0
                    and blind_hits_count > 0
                ):
                    self.last_demo_stats["context_blind_false_alerts"] += blind_hits_count
                    self.last_demo_stats["activity_aware_suppressed"] += blind_hits_count

        if self.forecaster is not None and not late_arrival and run_forecast:
            history = self.storage.get_telemetry(profile.patient_id, limit=60)
            forecast = self.forecaster.predict(profile, history, bands)
            if forecast is not None:
                self.storage.save_forecast(forecast)

        if self.alert_engine is not None and not late_arrival:
            alerts_updated = self.alert_engine.process_detections(
                profile=profile,
                packet=packet,
                detections=detections,
                forecast=forecast,
            )
            for alert in alerts_updated:
                self.storage.save_alert(alert)

        if gap_created is not None:
            logger.info(
                "telemetry_gap_recorded",
                extra={
                    "extra_fields": {
                        "patient_id": packet.patient_id,
                        "duration_s": gap_created.duration_seconds,
                        "expected_seq": f"{gap_created.expected_seq_start}-{gap_created.expected_seq_end}",
                    }
                },
            )

        return PacketProcessOutcome(
            inserted=True,
            late_arrival=late_arrival,
            gap_created=gap_created,
            detections=detections,
            alerts_updated=alerts_updated,
            forecast=forecast,
            context_blind_hits=blind_hits_count,
        )

    def process_batch(
        self, packets: List[TelemetryPacket], run_forecast: bool = False
    ) -> BatchProcessOutcome:
        # Sort chronologically before replay so gap reconciliation aligns cleanly
        ordered = sorted(packets, key=lambda p: (p.timestamp, p.seq))
        inserted = 0
        duplicates = 0
        late_packets = 0
        gaps_detected = 0
        alerts_triggered = 0

        for idx, pkt in enumerate(ordered):
            is_last = idx == len(ordered) - 1
            res = self.process_packet(pkt, run_forecast=(run_forecast or is_last))
            if res.inserted:
                inserted += 1
                if res.late_arrival:
                    late_packets += 1
                if res.gap_created is not None:
                    gaps_detected += 1
                alerts_triggered += len(res.alerts_updated)
            else:
                duplicates += 1

        return BatchProcessOutcome(
            received=len(packets),
            inserted=inserted,
            duplicates=duplicates,
            late_packets=late_packets,
            gaps_detected=gaps_detected,
            alerts_triggered=alerts_triggered,
        )

    async def notify_dashboard(self, event_type: str, payload: Dict[str, Any]) -> None:
        await self.hub.broadcast(
            {
                "type": event_type,
                "ts": datetime.now(timezone.utc).isoformat(),
                "payload": payload,
            }
        )
