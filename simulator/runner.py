from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set, Tuple

from pose_adapter import PoseSourceAdapter, SimulatedPoseAdapter
from shared.schemas import ActivityState, PatientProfile, PoseContextFrame, SensorHealth, TelemetryPacket

from .injectors import InjectedEvent, ScenarioType, active_events_by_patient, build_benchmark_schedule
from .profiles import get_patient_profiles


@dataclass
class SimulatedTick:
    packet: TelemetryPacket
    ground_truth_labels: Set[ScenarioType]
    is_offline: bool = False
    is_artifact: bool = False
    is_sensor_dropout: bool = False


class PhysiologicalResponder:
    """Lag-filtered HR/RR generator reactive to either simulated or live camera pose states."""

    def __init__(self) -> None:
        self._hr_state: Dict[str, float] = {}
        self._rr_state: Dict[str, float] = {}

    def step_vitals(
        self,
        profile: PatientProfile,
        pose: PoseContextFrame,
        rng: random.Random,
        step: int,
    ) -> Tuple[float, float, float, float, float, float, float]:
        prev_hr = self._hr_state.get(profile.patient_id, profile.resting_hr)
        prev_rr = self._rr_state.get(profile.patient_id, profile.resting_rr)

        if pose.activity_state == "exercise":
            target_hr = profile.exercise_hr_peak - 4.0 + 3.0 * math.sin(step * 0.25)
            target_rr = profile.resting_rr + 8.5
            sbp_delta = 22.0
            dbp_delta = 6.0
            act_level = 0.85
            tau_hr = 0.28
        elif pose.activity_state == "walking":
            target_hr = profile.resting_hr + 24.0 + 2.0 * math.sin(step * 0.3)
            target_rr = profile.resting_rr + 4.5
            sbp_delta = 12.0
            dbp_delta = 3.0
            act_level = 0.48
            tau_hr = 0.24
        elif pose.activity_state == "recovery":
            target_hr = profile.resting_hr + 4.0
            target_rr = profile.resting_rr + 1.0
            sbp_delta = 4.0
            dbp_delta = 1.0
            act_level = 0.18
            tau_hr = 0.36  # Normal crisp HR recovery decay
        else:
            target_hr = profile.resting_hr + 1.8 * math.sin(step * 0.18)
            target_rr = profile.resting_rr + 0.5 * math.sin(step * 0.2)
            sbp_delta = 0.0
            dbp_delta = 0.0
            act_level = 0.08
            tau_hr = 0.30

        hr = prev_hr + tau_hr * (target_hr - prev_hr) + rng.gauss(0.0, 1.5)
        rr = prev_rr + 0.32 * (target_rr - prev_rr) + rng.gauss(0.0, 0.5)
        self._hr_state[profile.patient_id] = hr
        self._rr_state[profile.patient_id] = rr

        spo2 = profile.resting_spo2 + 0.25 * math.cos(step * 0.15) + rng.gauss(0.0, 0.25)
        temp_c = profile.resting_temp_c + rng.gauss(0.0, 0.06)
        sbp = profile.resting_sbp + sbp_delta + rng.gauss(0.0, 2.5)
        dbp = profile.resting_dbp + dbp_delta + rng.gauss(0.0, 1.8)
        return hr, spo2, temp_c, rr, sbp, dbp, act_level


class CohortSimulator:
    """Deterministic telemetry + ReMotion pose stream simulator with scenario injection."""

    def __init__(
        self,
        seed: int = 42,
        pose_adapter: Optional[PoseSourceAdapter] = None,
        profiles: Optional[List[PatientProfile]] = None,
        schedule: Optional[List[InjectedEvent]] = None,
    ) -> None:
        self.seed = seed
        self.rng = random.Random(seed)
        self.pose_adapter = pose_adapter or SimulatedPoseAdapter()
        self.profiles = profiles or get_patient_profiles()
        self.schedule = schedule if schedule is not None else build_benchmark_schedule()
        self.events_by_patient = active_events_by_patient(self.schedule)
        self.responder = PhysiologicalResponder()

    def generate_stream(
        self,
        steps_per_patient: int = 240,
        step_interval_sec: float = 2.0,
        start_time: Optional[datetime] = None,
    ) -> Dict[str, List[SimulatedTick]]:
        base_ts = start_time or datetime(2026, 12, 18, 8, 0, 0, tzinfo=timezone.utc)
        output: Dict[str, List[SimulatedTick]] = {}

        for p_idx, profile in enumerate(self.profiles):
            ticks: List[SimulatedTick] = []
            patient_events = self.events_by_patient.get(profile.patient_id, [])
            p_rng = random.Random(self.seed + p_idx * 131)

            for step in range(steps_per_patient):
                ts = base_ts + timedelta(seconds=step * step_interval_sec)
                matched = [
                    ev for ev in patient_events if ev.start_step <= step <= ev.end_step
                ]
                active_scenarios: Set[ScenarioType] = {ev.scenario for ev in matched}

                override_state: Optional[ActivityState] = None
                if "fall_event" in active_scenarios:
                    override_state = "fall"
                elif "resting_tachycardia" in active_scenarios or "fever_onset" in active_scenarios or "resting_bradycardia" in active_scenarios or "tachypnea" in active_scenarios or "diastolic_hypertension" in active_scenarios:
                    override_state = "rest"
                elif "abnormal_hr_recovery" in active_scenarios:
                    override_state = "recovery"
                elif "rom_decline" in active_scenarios:
                    override_state = "exercise"

                pose = self.pose_adapter.get_frame(
                    profile, step, ts, override_state=override_state
                )
                hr, spo2, temp_c, rr, sbp, dbp, act_level = self.responder.step_vitals(
                    profile, pose, p_rng, step
                )

                is_offline = "connectivity_outage" in active_scenarios
                is_artifact = "artifact_noise" in active_scenarios
                is_dropout = "sensor_dropout" in active_scenarios
                quality = 1.0
                ground_truth: Set[ScenarioType] = set()

                if "resting_tachycardia" in active_scenarios:
                    ramp = min(1.0, (step - matched[0].start_step + 1) / 2.0)
                    hr = max(hr, profile.resting_hr + 42.0 * ramp)
                    ground_truth.add("resting_tachycardia")

                if "resting_bradycardia" in active_scenarios:
                    hr = min(hr, 40.0 if profile.beta_blocker else 44.0)
                    ground_truth.add("resting_bradycardia")

                if "tachypnea" in active_scenarios:
                    rr = max(rr, profile.resting_rr + 10.5)
                    ground_truth.add("tachypnea")

                if "diastolic_hypertension" in active_scenarios:
                    dbp = max(dbp, 102.0)
                    sbp = max(sbp, 148.0)
                    ground_truth.add("diastolic_hypertension")

                if "spo2_desaturation" in active_scenarios:
                    ramp = min(1.0, (step - matched[0].start_step + 1) / 3.0)
                    spo2 = profile.resting_spo2 - 6.8 * ramp
                    hr = max(hr, profile.resting_hr + 24.0 * ramp)
                    ground_truth.add("spo2_desaturation")

                if "fever_onset" in active_scenarios:
                    ramp = min(1.0, (step - matched[0].start_step + 1) / 6.0)
                    temp_c = profile.resting_temp_c + 1.8 * ramp
                    hr += 14.0 * ramp
                    ground_truth.add("fever_onset")

                if "slow_multiday_deterioration" in active_scenarios:
                    ev = next(e for e in matched if e.scenario == "slow_multiday_deterioration")
                    frac = (step - ev.start_step) / max(1, (ev.end_step - ev.start_step))
                    # Gradual subtle deterioration mimicking multi-day infection / fluid overload
                    spo2 -= 4.8 * frac
                    hr += 24.0 * frac
                    temp_c += 0.95 * frac
                    rr += 5.5 * frac
                    ground_truth.add("slow_multiday_deterioration")

                if "abnormal_hr_recovery" in active_scenarios:
                    # Heart rate stays stubbornly elevated instead of recovering cleanly
                    hr = profile.exercise_hr_peak - 6.0
                    self.responder._hr_state[profile.patient_id] = hr
                    ground_truth.add("abnormal_hr_recovery")

                if "rom_decline" in active_scenarios:
                    pose = pose.model_copy(
                        update={
                            "rom_deg": round(profile.target_rom_deg * 0.56, 1),
                            "rep_quality": 54.0,
                        }
                    )
                    ground_truth.add("rom_decline")

                if "fall_event" in active_scenarios:
                    spo2 = min(spo2, 89.0)
                    hr = max(hr, profile.resting_hr + 46.0)
                    sbp = 92.0
                    dbp = 60.0
                    ground_truth.add("fall_event")

                if is_artifact:
                    # Single transient motion spike flagged with degraded quality
                    hr += 42.0
                    spo2 -= 5.0
                    quality = 0.25

                if is_dropout:
                    quality = 0.0

                battery_pct = round(max(5.0, 96.0 - (p_idx * 3.5) - (step * 0.08)), 1)
                rssi_dbm = -92 if is_offline else int(-54 - (p_idx * 2) - (step % 7))
                sensor_health = SensorHealth(
                    ppg_ok=not (is_dropout or is_artifact),
                    temp_ok=not is_dropout,
                    imu_ok=not is_dropout,
                    bp_source="simulated",
                )

                packet = TelemetryPacket(
                    device_id=profile.device_id,
                    patient_id=profile.patient_id,
                    seq=step + 1,
                    timestamp=ts,
                    hr=round(max(25.0, min(240.0, hr)), 1),
                    spo2=round(max(55.0, min(100.0, spo2)), 1),
                    temp_c=round(max(33.0, min(42.5, temp_c)), 2),
                    rr=round(max(6.0, min(55.0, rr)), 1),
                    systolic_bp=round(max(60.0, min(240.0, sbp)), 1),
                    diastolic_bp=round(max(35.0, min(140.0, dbp)), 1),
                    activity_level=round(act_level, 2),
                    signal_quality=quality,
                    buffered_offline=is_offline,
                    pose_context=pose,
                    source="simulated",
                    battery_pct=battery_pct,
                    rssi_dbm=rssi_dbm,
                    firmware_version=None,
                    sensor_health=sensor_health,
                )
                ticks.append(
                    SimulatedTick(
                        packet=packet,
                        ground_truth_labels=ground_truth,
                        is_offline=is_offline,
                        is_artifact=is_artifact,
                        is_sensor_dropout=is_dropout,
                    )
                )

            output[profile.patient_id] = ticks

        return output
