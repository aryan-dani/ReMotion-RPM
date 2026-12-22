from __future__ import annotations

import asyncio
import random
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from edge_client.client import EdgeClient
from edge_client.local_buffer import LocalPacketBuffer
from pose_adapter.live_adapter import LiveMediaPipePoseAdapter
from pose_adapter.simulated_adapter import SimulatedPoseAdapter
from shared.schemas import ActivityState, PoseContextFrame, SensorHealth, TelemetryPacket
from simulator.injectors import ScenarioType, active_events_by_patient, build_benchmark_schedule
from simulator.runner import PhysiologicalResponder

from .logging_config import get_logger
from .pipeline import RPMPipeline

logger = get_logger("remotion.demo")

PoseMode = Literal["simulated", "camera"]


class DemoManager:
    """
    Coordinates accelerated multi-patient deterministic demo streaming,
    interactive scenario injection, EdgeClient offline outages, and live
    browser MediaPipe pose updates for the designated live demo patient.
    """

    def __init__(self, pipeline: RPMPipeline, buffer_dir: Path) -> None:
        self.pipeline = pipeline
        self.buffer_dir = buffer_dir
        self.buffer_dir.mkdir(parents=True, exist_ok=True)
        self.sim_adapter = SimulatedPoseAdapter()
        self.live_adapter = LiveMediaPipePoseAdapter(fallback_timeout_sec=6.0)
        self.responder = PhysiologicalResponder()
        self.schedule = build_benchmark_schedule()
        self.events_by_patient = active_events_by_patient(self.schedule)

        self._edge_buffers: Dict[str, LocalPacketBuffer] = {}
        self._edge_clients: Dict[str, EdgeClient] = {}
        self._seq_counters: Dict[str, int] = {}
        self._patient_ts: Dict[str, datetime] = {}
        self._manual_injections: Dict[str, tuple[ScenarioType, int]] = {}
        self._offline_since: Dict[str, datetime] = {}

        self.pose_mode: PoseMode = "simulated"
        self.running = False
        self.speed = 1.0
        self.step_idx = 0
        self.total_steps = 240
        self.sim_time = datetime(2026, 12, 18, 8, 0, 0, tzinfo=timezone.utc)
        self._last_live_emit_wall: float = 0.0
        self._task: Optional[asyncio.Task[Any]] = None
        self._step_lock = threading.RLock()

    def close(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        for buf in self._edge_buffers.values():
            buf.close()
        self._edge_buffers.clear()
        self._edge_clients.clear()

    def _ensure_edge_client(self, patient_id: str) -> EdgeClient:
        if patient_id not in self._edge_clients:
            buf = LocalPacketBuffer(self.buffer_dir / f"edge_{patient_id}.db")
            self._edge_buffers[patient_id] = buf

            def transport(packets: List[TelemetryPacket]) -> dict:
                run_fc = (len(packets) == 1) and (self.step_idx % 3 == 0 or packets[0].patient_id == "patient-05")
                if len(packets) == 1:
                    out = self.pipeline.process_packet(packets[0], run_forecast=run_fc)
                    return {"inserted": 1 if out.inserted else 0, "duplicates": 0 if out.inserted else 1}
                res = self.pipeline.process_batch(packets, run_forecast=True)
                return {
                    "inserted": res.inserted,
                    "duplicates": res.duplicates,
                }

            self._edge_clients[patient_id] = EdgeClient(buf, transport_fn=transport)
        return self._edge_clients[patient_id]

    def _reset_buffers(self) -> None:
        for buf in self._edge_buffers.values():
            buf.close()
        self._edge_buffers.clear()
        self._edge_clients.clear()
        for f in self.buffer_dir.glob("edge_*.db*"):
            try:
                f.unlink()
            except OSError:
                pass
        self._seq_counters.clear()
        self._patient_ts.clear()
        self._manual_injections.clear()
        self._offline_since.clear()
        self.sim_adapter.reset()
        self.live_adapter.clear_patient("patient-01")
        self.responder = PhysiologicalResponder()
        self.step_idx = 0
        self.sim_time = datetime(2026, 12, 18, 8, 0, 0, tzinfo=timezone.utc)

    def _build_packet_for_patient(
        self, p_idx: int, patient_id: str, step: int, sim_ts: datetime
    ) -> tuple[TelemetryPacket, bool]:
        profile = self.pipeline.storage.get_patient(patient_id)
        assert profile is not None
        rng = random.Random(42 + p_idx * 131 + step * 17)
        matched = [ev for ev in self.events_by_patient.get(patient_id, []) if ev.start_step <= step <= ev.end_step]
        active_scenarios = {ev.scenario for ev in matched}

        manual_entry = self._manual_injections.get(patient_id)
        if manual_entry is not None:
            sc_name, remaining = manual_entry
            active_scenarios.add(sc_name)
            if remaining <= 1:
                self._manual_injections.pop(patient_id, None)
            else:
                self._manual_injections[patient_id] = (sc_name, remaining - 1)

        override_state: Optional[ActivityState] = None
        if "fall_event" in active_scenarios:
            override_state = "fall"
        elif "resting_tachycardia" in active_scenarios or "fever_onset" in active_scenarios or "resting_bradycardia" in active_scenarios or "tachypnea" in active_scenarios or "diastolic_hypertension" in active_scenarios:
            override_state = "rest"
        elif "abnormal_hr_recovery" in active_scenarios:
            override_state = "recovery"
        elif "rom_decline" in active_scenarios:
            override_state = "exercise"

        use_live_pose = (
            profile.is_live_demo_patient
            and self.pose_mode == "camera"
            and manual_entry is None
        )
        if use_live_pose:
            pose = self.live_adapter.get_frame(profile, step, sim_ts, override_state=override_state)
        else:
            pose = self.sim_adapter.get_frame(profile, step, sim_ts, override_state=override_state)

        hr, spo2, temp_c, rr, sbp, dbp, act_level = self.responder.step_vitals(
            profile, pose, rng, step
        )
        is_offline_scheduled = "connectivity_outage" in active_scenarios
        quality = 1.0

        if "resting_tachycardia" in active_scenarios:
            hr = max(hr, profile.resting_hr + 42.0)
        if "resting_bradycardia" in active_scenarios:
            hr = min(hr, 40.0 if profile.beta_blocker else 44.0)
        if "tachypnea" in active_scenarios:
            rr = max(rr, profile.resting_rr + 10.5)
        if "diastolic_hypertension" in active_scenarios:
            dbp = max(dbp, 102.0)
            sbp = max(sbp, 148.0)
        if "spo2_desaturation" in active_scenarios:
            spo2 = profile.resting_spo2 - 6.8
            hr = max(hr, profile.resting_hr + 24.0)
        if "fever_onset" in active_scenarios:
            temp_c = profile.resting_temp_c + 1.8
            hr += 14.0
        if "slow_multiday_deterioration" in active_scenarios:
            ev = next(e for e in matched if e.scenario == "slow_multiday_deterioration")
            frac = (step - ev.start_step) / max(1, ev.end_step - ev.start_step)
            spo2 -= 4.8 * frac
            hr += 24.0 * frac
            temp_c += 0.95 * frac
            rr += 5.5 * frac
        if "abnormal_hr_recovery" in active_scenarios:
            hr = profile.exercise_hr_peak - 6.0
            self.responder._hr_state[patient_id] = hr
        if "rom_decline" in active_scenarios:
            pose = pose.model_copy(
                update={
                    "rom_deg": round(profile.target_rom_deg * 0.56, 1),
                    "rep_quality": 54.0,
                }
            )
        if "fall_event" in active_scenarios:
            pose = pose.model_copy(update={"activity_state": "fall", "fall_detected": True, "fall_confidence": 0.94})
            spo2 = min(spo2, 89.0)
            hr = max(hr, profile.resting_hr + 46.0)
            sbp = 92.0
            dbp = 60.0
        if "artifact_noise" in active_scenarios:
            hr += 42.0
            spo2 -= 5.0
            quality = 0.25
        if "sensor_dropout" in active_scenarios:
            quality = 0.1

        seq = self._seq_counters.get(patient_id, 0) + 1
        self._seq_counters[patient_id] = seq

        edge = self._ensure_edge_client(patient_id)
        will_buffer = edge.offline or is_offline_scheduled
        is_dropout = "sensor_dropout" in active_scenarios
        is_artifact = "artifact_noise" in active_scenarios
        src = "live_camera_hybrid" if use_live_pose else "simulated"
        battery_pct = round(max(6.0, 94.0 - (p_idx * 3.0) - (step * 0.08)), 1)
        rssi_dbm = -94 if will_buffer else int(-55 - (p_idx * 2) - (step % 6))
        pkt = TelemetryPacket(
            device_id=profile.device_id,
            patient_id=patient_id,
            seq=seq,
            timestamp=sim_ts,
            hr=round(max(30.0, min(220.0, hr)), 1),
            spo2=round(max(65.0, min(100.0, spo2)), 1),
            temp_c=round(max(34.0, min(42.0, temp_c)), 2),
            rr=round(max(6.0, min(48.0, rr)), 1),
            systolic_bp=round(max(60.0, min(230.0, sbp)), 1),
            diastolic_bp=round(max(40.0, min(130.0, dbp)), 1),
            activity_level=round(act_level, 2),
            signal_quality=round(quality, 2),
            buffered_offline=will_buffer,
            pose_context=pose,
            source=src,  # type: ignore[arg-type]
            battery_pct=battery_pct,
            rssi_dbm=rssi_dbm,
            firmware_version=None,
            sensor_health=SensorHealth(
                ppg_ok=not (is_dropout or is_artifact),
                temp_ok=not is_dropout,
                imu_ok=not is_dropout,
                bp_source="simulated",
            ),
        )
        return pkt, is_offline_scheduled

    def _next_patient_ts(self, patient_id: str, min_ts: Optional[datetime] = None) -> datetime:
        prev = self._patient_ts.get(patient_id)
        if prev is None:
            nxt = min_ts or self.sim_time
        else:
            candidate = prev + timedelta(seconds=2.0)
            nxt = max(candidate, min_ts) if min_ts is not None else candidate
        self._patient_ts[patient_id] = nxt
        return nxt

    def set_speed(self, speed: float) -> Dict[str, Any]:
        self.speed = max(0.25, min(10.0, speed))
        self.pipeline.last_demo_stats["speed"] = self.speed
        return dict(self.pipeline.last_demo_stats)

    def step_once(self) -> Dict[str, Any]:
        with self._step_lock:
            patients = self.pipeline.storage.list_patients()
            sim_ts = self.sim_time
            offline_list: List[str] = []

            for p_idx, p in enumerate(patients):
                edge = self._ensure_edge_client(p.patient_id)
                p_ts = self._next_patient_ts(p.patient_id, min_ts=sim_ts)
                pkt, scheduled_offline = self._build_packet_for_patient(
                    p_idx, p.patient_id, self.step_idx, p_ts
                )

                if scheduled_offline and not edge.offline:
                    # Scheduled demo outage temporarily switches edge offline, then replays cleanly
                    edge.buffer.enqueue(pkt)
                    offline_list.append(p.patient_id)
                    self._offline_since.setdefault(p.patient_id, p_ts)
                elif edge.offline:
                    edge.emit(pkt)
                    offline_list.append(p.patient_id)
                    self._offline_since.setdefault(p.patient_id, p_ts)
                else:
                    self._offline_since.pop(p.patient_id, None)
                    edge.emit(pkt)

            if self.pipeline.alert_engine is not None and self._offline_since:
                self.pipeline.alert_engine.check_offline_watchdogs(
                    sim_ts, offline_overrides=self._offline_since
                )

            self.step_idx += 1
            self.sim_time = sim_ts + timedelta(seconds=2.0)

            self.pipeline.last_demo_stats.update(
                {
                    "running": self.running,
                    "step": self.step_idx,
                    "total_steps": self.total_steps,
                    "speed": self.speed,
                    "sim_time": sim_ts.isoformat(),
                    "offline_patients": offline_list,
                    "live_pose_mode": self.pose_mode,
                }
            )
            return dict(self.pipeline.last_demo_stats)

    async def start(
        self, speed: float = 1.0, reset: bool = True, prewarm: bool = True
    ) -> Dict[str, Any]:
        await self.stop()
        self.speed = max(0.25, min(10.0, speed))
        if reset:
            self._reset_buffers()
            self.pipeline.reset_runtime_state()
            self.pipeline.seed_default_profiles()
            if prewarm:
                for _ in range(44):
                    self.step_once()

        self.running = True
        self.pipeline.last_demo_stats["running"] = True
        self._task = asyncio.create_task(self._run_loop())
        return dict(self.pipeline.last_demo_stats)

    async def stop(self) -> Dict[str, Any]:
        self.running = False
        self.pipeline.last_demo_stats["running"] = False
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        return dict(self.pipeline.last_demo_stats)

    async def _run_loop(self) -> None:
        try:
            while self.running and self.step_idx < self.total_steps:
                stats = await asyncio.to_thread(self.step_once)
                await self.pipeline.notify_dashboard("demo_tick", stats)
                await asyncio.sleep(max(0.08, 0.85 / self.speed))
            self.running = False
            self.pipeline.last_demo_stats["running"] = False
            await self.pipeline.notify_dashboard("demo_complete", self.pipeline.last_demo_stats)
        except asyncio.CancelledError:
            self.running = False

    def set_outage(self, patient_id: str, offline: bool) -> Dict[str, Any]:
        with self._step_lock:
            edge = self._ensure_edge_client(patient_id)
            edge.set_offline(offline)
            replayed = 0
            if offline:
                self._offline_since.setdefault(patient_id, self.sim_time)
                if patient_id not in self.pipeline.last_demo_stats["offline_patients"]:
                    self.pipeline.last_demo_stats["offline_patients"].append(patient_id)
            else:
                self._offline_since.pop(patient_id, None)
                sync_res = edge.flush_buffered()
                replayed = sync_res.replayed
                self.pipeline.last_demo_stats["offline_patients"] = [
                    pid for pid in self.pipeline.last_demo_stats["offline_patients"] if pid != patient_id
                ]
            return {
                "patient_id": patient_id,
                "offline": offline,
                "buffered": edge.buffer.size(),
                "replayed": replayed,
            }

    def inject_scenario(
        self, patient_id: str, scenario: ScenarioType, duration_ticks: int = 8
    ) -> Dict[str, Any]:
        with self._step_lock:
            self._manual_injections[patient_id] = (scenario, max(2, duration_ticks))
            patients = self.pipeline.storage.list_patients()
            p_idx = next((i for i, p in enumerate(patients) if p.patient_id == patient_id), 0)
            for _ in range(2):
                p_ts = self._next_patient_ts(patient_id)
                pkt, _ = self._build_packet_for_patient(p_idx, patient_id, self.step_idx, p_ts)
                edge = self._ensure_edge_client(patient_id)
                edge.emit(pkt)
            return {
                "patient_id": patient_id,
                "scenario": scenario,
                "duration_ticks": duration_ticks,
            }

    def set_pose_mode(self, mode: PoseMode) -> Dict[str, Any]:
        self.pose_mode = mode
        if mode == "simulated":
            self.live_adapter.clear_patient("patient-01")
        self.pipeline.last_demo_stats["live_pose_mode"] = mode
        return {"live_pose_mode": mode}

    def ingest_live_camera_pose(
        self, frame: PoseContextFrame, patient_id: str = "patient-01"
    ) -> Dict[str, Any]:
        with self._step_lock:
            p_ts = self._patient_ts.get(patient_id, self.sim_time)
            self.live_adapter.push_external_frame(patient_id, frame, p_ts)
            self.pose_mode = "camera"
            self.pipeline.last_demo_stats["live_pose_mode"] = "camera"

            now_wall = time.monotonic()
            emitted = False
            if now_wall - self._last_live_emit_wall >= 0.85 or frame.fall_detected:
                self._last_live_emit_wall = now_wall
                patients = self.pipeline.storage.list_patients()
                p_idx = next((i for i, p in enumerate(patients) if p.patient_id == patient_id), 0)
                next_ts = self._next_patient_ts(patient_id)
                self.live_adapter.push_external_frame(patient_id, frame, next_ts)
                pkt, _ = self._build_packet_for_patient(p_idx, patient_id, self.step_idx, next_ts)
                self._ensure_edge_client(patient_id).emit(pkt)
                emitted = True

            return {
                "accepted": True,
                "emitted_telemetry": emitted,
                "pose_mode": self.pose_mode,
                "context_blind_false_alerts": self.pipeline.last_demo_stats["context_blind_false_alerts"],
            }
