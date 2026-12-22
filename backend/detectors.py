from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional

import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler

from backend.baseline_engine import BaselineEngine
from shared.schemas import (
    BaselineBand,
    DataGapRecord,
    DetectionExplanation,
    PatientProfile,
    TelemetryPacket,
)


@dataclass
class PatientDetectorState:
    cusum: Dict[str, float] = field(default_factory=lambda: defaultdict(float))
    streaks: Dict[str, int] = field(default_factory=lambda: defaultdict(int))
    recent_exercise_hr_peak: Optional[float] = None
    ticks_since_exercise: int = 0
    ticks_since_active: int = 10
    prev_hr: Optional[float] = None
    recovery_ticks: int = 0
    clean_features: Deque[List[float]] = field(default_factory=lambda: deque(maxlen=150))
    global_hr_history: Deque[float] = field(default_factory=lambda: deque(maxlen=120))
    scaler: Optional[StandardScaler] = None
    iso_forest: Optional[IsolationForest] = None
    samples_since_fit: int = 0

    def reset_transient_streaks(self) -> None:
        self.cusum.clear()
        self.streaks.clear()


MAINTENANCE_RULES = frozenset({"sensor_detached", "battery_low", "device_offline_too_long"})


def compute_news2_reference(packet: TelemetryPacket) -> int:
    """
    Illustrative NEWS2-inspired aggregate score using wearable-observable vitals
    (RR, SpO2, SBP, HR, Temp). Omits AVPU consciousness and supplemental O2, which
    wearables cannot observe. Reference only, not clinically validated.
    """
    score = 0
    rr = packet.rr
    if rr <= 8 or rr >= 25:
        score += 3
    elif 21 <= rr <= 24:
        score += 2
    elif 9 <= rr <= 11:
        score += 1

    spo2 = packet.spo2
    if spo2 <= 91:
        score += 3
    elif spo2 <= 93:
        score += 2
    elif spo2 <= 95:
        score += 1

    sbp = packet.systolic_bp
    if sbp <= 90 or sbp >= 220:
        score += 3
    elif 91 <= sbp <= 100:
        score += 2
    elif 101 <= sbp <= 110:
        score += 1

    hr = packet.hr
    if hr <= 40 or hr >= 131:
        score += 3
    elif 111 <= hr <= 130:
        score += 2
    elif hr <= 50 or 91 <= hr <= 110:
        score += 1

    temp = packet.temp_c
    if temp <= 35.0:
        score += 3
    elif temp >= 39.1:
        score += 2
    elif temp <= 36.0 or 38.1 <= temp <= 39.0:
        score += 1

    return score


class AnomalyDetector:
    """
    Activity-aware anomaly detection engine combining personal activity-conditioned
    z-scores, tabular CUSUM drift tracking, clinical safety rules, ReMotion pose checks,
    and secondary per-patient Isolation Forest multivariate corroboration.
    """

    def __init__(self, baseline_engine: BaselineEngine, cfg: Dict[str, Any]) -> None:
        self.baselines = baseline_engine
        self.cfg = cfg
        dcfg = cfg["detectors"]
        self.min_quality = float(cfg["baselines"]["min_signal_quality"])
        self.z_warn = float(dcfg["z_warn"])
        self.z_crit = float(dcfg["z_crit"])
        self.persist_warn = int(dcfg["persistence_warn_ticks"])
        self.cusum_k = float(dcfg["cusum_k"])
        self.cusum_h = float(dcfg["cusum_h"])
        self.hr_brady_rest_floor = float(dcfg.get("hr_brady_rest_floor", 48.0))
        self.hr_brady_bb_floor = float(dcfg.get("hr_brady_beta_blocker_floor", 42.0))
        self.hr_brady_drop_delta = float(dcfg.get("hr_brady_drop_delta", 18.0))
        self.bb_exertion_cap_delta = float(dcfg.get("beta_blocker_exertion_cap_delta", 10.0))
        self.bb_hrr_min_drop = float(dcfg.get("beta_blocker_hrr_min_drop_bpm", 8.0))
        self.spo2_warn = float(dcfg["spo2_warn_floor"])
        self.spo2_crit = float(dcfg["spo2_crit_floor"])
        self.spo2_rapid_drop = float(dcfg["spo2_rapid_drop_pct"])
        self.temp_warn = float(dcfg["temp_warn_c"])
        self.temp_crit = float(dcfg["temp_crit_c"])
        self.rr_warn_high = float(dcfg.get("rr_warn_high", 22.0))
        self.rr_crit_high = float(dcfg.get("rr_crit_high", 27.0))
        self.rr_warn_low = float(dcfg.get("rr_warn_low", 10.0))
        self.rr_crit_low = float(dcfg.get("rr_crit_low", 8.0))
        self.bp_sys_crit_high = float(dcfg["bp_sys_crit_high"])
        self.bp_sys_crit_low = float(dcfg["bp_sys_crit_low"])
        self.bp_sys_warn_high = float(dcfg["bp_sys_warn_high"])
        self.bp_dia_warn_high = float(dcfg.get("bp_dia_warn_high", 96.0))
        self.bp_dia_crit_high = float(dcfg.get("bp_dia_crit_high", 110.0))
        self.bp_dia_crit_low = float(dcfg.get("bp_dia_crit_low", 55.0))
        self.hrr_min_drop = float(dcfg["hrr_min_drop_bpm"])
        self.rom_drop_ratio = float(dcfg["rom_drop_ratio"])
        self.fall_conf_min = float(dcfg["fall_conf_min"])
        self.sensor_detached_streak = int(dcfg.get("sensor_detached_streak", 6))
        self.iso_contamination = float(dcfg["isolation_forest_contamination"])
        self.iso_threshold = float(dcfg["isolation_forest_score_threshold"])
        self.iso_standalone_enabled = bool(dcfg.get("isolation_forest_standalone_enabled", True))
        self.iso_standalone_streak = int(dcfg.get("isolation_forest_standalone_streak", 3))
        acfg = cfg.get("alerts", {})
        self.battery_low_warn_pct = float(acfg.get("battery_low_warn_pct", 20.0))
        self.battery_crit_pct = float(acfg.get("battery_crit_pct", 10.0))

        self._states: Dict[str, PatientDetectorState] = defaultdict(PatientDetectorState)

    def compute_news2_reference(self, packet: TelemetryPacket) -> int:
        return compute_news2_reference(packet)

    def reset_patient(self, patient_id: str) -> None:
        self._states.pop(patient_id, None)

    def _bump(self, st: PatientDetectorState, key: str, active: bool) -> int:
        if active:
            st.streaks[key] = st.streaks.get(key, 0) + 1
        else:
            st.streaks[key] = 0
        return st.streaks[key]

    def _update_directional_cusum(
        self, st: PatientDetectorState, metric: str, z_dir: float
    ) -> float:
        if z_dir <= 0.4:
            # Fast release back toward zero once reading returns near personal baseline
            st.cusum[metric] = max(0.0, st.cusum[metric] - max(self.cusum_k, 1.15))
        else:
            val = st.cusum[metric] + z_dir - self.cusum_k
            st.cusum[metric] = min(val, self.cusum_h + 1.8)
        return st.cusum[metric]

    def _maybe_update_isolation_forest(
        self,
        st: PatientDetectorState,
        packet: TelemetryPacket,
        rest_hr: float,
        is_normal_tick: bool,
    ) -> Optional[DetectionExplanation]:
        feat = [
            packet.hr - rest_hr,
            packet.spo2,
            packet.temp_c,
            packet.rr,
            packet.systolic_bp,
            packet.activity_level,
            packet.pose_context.rom_deg if packet.pose_context.activity_state == "exercise" else 0.0,
        ]

        if is_normal_tick:
            st.clean_features.append(feat)
            st.samples_since_fit += 1
            if len(st.clean_features) >= 36 and (
                st.iso_forest is None or st.samples_since_fit >= 60
            ):
                arr = np.asarray(st.clean_features, dtype=float)
                scaler = StandardScaler()
                scaled = scaler.fit_transform(arr)
                forest = IsolationForest(
                    contamination=self.iso_contamination,
                    random_state=42,
                    n_estimators=30,
                )
                forest.fit(scaled)
                st.scaler = scaler
                st.iso_forest = forest
                st.samples_since_fit = 0
            return None

        if st.iso_forest is not None and st.scaler is not None:
            scaled = st.scaler.transform(np.asarray([feat], dtype=float))
            score = float(st.iso_forest.decision_function(scaled)[0])
            streak = self._bump(st, "iso_forest", score < self.iso_threshold)
            if streak >= self.persist_warn:
                return DetectionExplanation(
                    rule_key="isolation_forest_multivariate",
                    tier="info",
                    signal="multivariate",
                    observed_value=round(score, 3),
                    baseline_ref=f"decision >= {self.iso_threshold:.2f}",
                    deviation_z=round(abs(score) * 10.0, 2),
                    activity_context=packet.pose_context.activity_state,
                    title="Multivariate Vital Outlier",
                    rationale=(
                        f"Secondary Isolation Forest flagged unusual joint vital pattern "
                        f"(score {score:.3f} vs >= {self.iso_threshold:.2f}) during "
                        f"{packet.pose_context.activity_state}."
                    ),
                )
        else:
            self._bump(st, "iso_forest", False)
        return None

    def evaluate(
        self,
        profile: PatientProfile,
        packet: TelemetryPacket,
        baselines: Dict[str, BaselineBand],
        gap_created: Optional[DataGapRecord] = None,
    ) -> List[DetectionExplanation]:
        st = self._states[profile.patient_id]
        pose = packet.pose_context
        state = pose.activity_state

        # Connectivity gap suppression: reset accumulators so missing intervals never
        # accumulate false drift or spurious delta alarms when packets resume.
        if gap_created is not None:
            st.reset_transient_streaks()

        # Check wearable battery maintenance flag (non-clinical info alert)
        maint_findings: List[DetectionExplanation] = []
        if packet.battery_pct is not None and packet.battery_pct <= self.battery_low_warn_pct:
            is_crit_batt = packet.battery_pct <= self.battery_crit_pct
            maint_findings.append(
                DetectionExplanation(
                    rule_key="battery_low",
                    tier="warning" if is_crit_batt else "info",
                    signal="battery_pct",
                    observed_value=round(packet.battery_pct, 1),
                    baseline_ref=f"> {self.battery_low_warn_pct:.0f}%",
                    deviation_z=round((self.battery_low_warn_pct - packet.battery_pct) / 5.0, 2),
                    activity_context="device",
                    title="Wearable Band Battery Low",
                    rationale=(
                        f"{packet.device_id} battery is at {packet.battery_pct:.1f}% "
                        f"({'charge soon to prevent gap' if is_crit_batt else 'charge tonight'})."
                    ),
                )
            )

        # Sensor dropout or motion artifact suppression (< min_signal_quality)
        if packet.signal_quality < self.min_quality:
            poor_streak = st.streaks.get("poor_signal", 0) + 1
            st.streaks["poor_signal"] = poor_streak
            if poor_streak >= self.sensor_detached_streak:
                maint_findings.append(
                    DetectionExplanation(
                        rule_key="sensor_detached",
                        tier="info",
                        signal="signal_quality",
                        observed_value=round(packet.signal_quality, 2),
                        baseline_ref=f">= {self.min_quality:.2f}",
                        deviation_z=round((self.min_quality - packet.signal_quality) / 0.15, 2),
                        activity_context="device",
                        title="Check Wearable Band Contact / Strap",
                        rationale=(
                            f"Signal quality stayed below {self.min_quality:.2f} for {poor_streak} "
                            f"consecutive readings on {packet.device_id} (ppg_ok={packet.sensor_health.ppg_ok}). "
                            f"Clinical vital alerts paused until contact stabilizes."
                        ),
                    )
                )
            return maint_findings
        st.streaks["poor_signal"] = 0

        findings: List[DetectionExplanation] = list(maint_findings)

        rest_hr, rest_hr_std, rest_warm = self.baselines.resolve_reference(
            profile, baselines, "rest", "hr"
        )
        rest_spo2, rest_spo2_std, _ = self.baselines.resolve_reference(
            profile, baselines, "rest", "spo2"
        )
        act_hr, act_hr_std, act_warm = self.baselines.resolve_reference(
            profile, baselines, state, "hr"
        )
        ex_rom_ref, ex_rom_std, _ = self.baselines.resolve_reference(
            profile, baselines, "exercise", "rom_deg"
        )
        temp_ref, temp_std, _ = self.baselines.resolve_reference(
            profile, baselines, "rest", "temp_c"
        )
        rr_ref, rr_std, _ = self.baselines.resolve_reference(
            profile, baselines, state, "rr"
        )

        # Track recent exercise peak & transition settling for HRR and cooldown filtering
        if state == "exercise":
            st.recovery_ticks = 0
            st.ticks_since_exercise = 0
            st.ticks_since_active = 0
            if st.recent_exercise_hr_peak is None or packet.hr > st.recent_exercise_hr_peak:
                st.recent_exercise_hr_peak = packet.hr
        elif state in ("walking", "recovery", "fall"):
            st.ticks_since_active = 0
            if state == "recovery":
                st.recovery_ticks += 1
            else:
                st.recovery_ticks = 0
                st.ticks_since_exercise += 1
        else:
            st.recovery_ticks = 0
            st.ticks_since_active += 1
            if st.ticks_since_exercise > 25:
                st.recent_exercise_hr_peak = None
            else:
                st.ticks_since_exercise += 1

        # 1. Fall Event (highest life-safety signal from ReMotion pose kinematics)
        if pose.fall_detected and pose.fall_confidence >= self.fall_conf_min:
            findings.append(
                DetectionExplanation(
                    rule_key="fall_detected",
                    tier="critical",
                    signal="pose_fall",
                    observed_value=round(pose.fall_confidence, 2),
                    baseline_ref=f"fall_conf < {self.fall_conf_min:.2f}",
                    deviation_z=5.0,
                    activity_context=state,
                    title="Possible Fall Detected",
                    rationale=(
                        f"Pose kinematics detected fall (confidence {pose.fall_confidence:.0%}) "
                        f"with concurrent HR {packet.hr:.0f} bpm, SpO2 {packet.spo2:.1f}%, SBP {packet.systolic_bp:.0f} mmHg."
                    ),
                )
            )

        # 2. SpO2 Desaturation (clinical floor + personalized rapid drop)
        spo2_drop = rest_spo2 - packet.spo2
        spo2_crit = packet.spo2 <= self.spo2_crit
        spo2_warn = packet.spo2 <= self.spo2_warn or spo2_drop >= self.spo2_rapid_drop
        spo2_streak = self._bump(st, "spo2_low", spo2_crit or spo2_warn)
        if spo2_crit or spo2_streak >= self.persist_warn:
            tier = "critical" if spo2_crit else "warning"
            z_spo2 = round((rest_spo2 - packet.spo2) / max(rest_spo2_std, 0.5), 2)
            findings.append(
                DetectionExplanation(
                    rule_key="spo2_desaturation",
                    tier=tier,
                    signal="spo2",
                    observed_value=round(packet.spo2, 1),
                    baseline_ref=f"{rest_spo2:.1f}% +/- {rest_spo2_std:.1f}%",
                    deviation_z=z_spo2,
                    activity_context=state,
                    title="SpO2 Desaturation",
                    rationale=(
                        f"Oxygen saturation dropped to {packet.spo2:.1f}% "
                        f"({spo2_drop:.1f}% below personal baseline {rest_spo2:.1f}%) during {state}."
                    ),
                )
            )

        # 3. Activity-Conditioned Heart Rate Evaluation (Beta-Blocker Aware)
        hr_z_act = (packet.hr - act_hr) / max(act_hr_std, 2.0)
        bb_note = " (beta-blocker adjusted)" if profile.beta_blocker else ""
        if state == "rest":
            actively_cooling = (
                st.ticks_since_active <= 5
                and st.prev_hr is not None
                and packet.hr < st.prev_hr - 1.5
            )
            is_tachy = (not actively_cooling) and hr_z_act >= self.z_warn and packet.hr >= rest_hr + 18.0
            streak = self._bump(st, "rest_tachy", is_tachy)
            if streak >= self.persist_warn and (rest_warm or packet.hr >= profile.resting_hr + 28.0):
                tier = "critical" if hr_z_act >= self.z_crit and packet.hr >= rest_hr + 30.0 else "warning"
                findings.append(
                    DetectionExplanation(
                        rule_key="resting_tachycardia",
                        tier=tier,
                        signal="hr",
                        observed_value=round(packet.hr, 1),
                        baseline_ref=f"rest {rest_hr:.1f} +/- {rest_hr_std:.1f} bpm",
                        deviation_z=round(hr_z_act, 2),
                        activity_context="rest",
                        title="Resting Tachycardia",
                        rationale=(
                            f"Heart rate is {packet.hr:.0f} bpm while patient is at rest "
                            f"(+{packet.hr - rest_hr:.0f} bpm, z={hr_z_act:.1f} vs resting baseline){bb_note}."
                        ),
                    )
                )
            # Resting bradycardia (beta-blocker adjusted floor)
            brady_floor = self.hr_brady_bb_floor if profile.beta_blocker else self.hr_brady_rest_floor
            is_brady = (
                packet.hr <= brady_floor
                or (rest_warm and packet.hr <= rest_hr - self.hr_brady_drop_delta and packet.hr < 55.0)
            )
            brady_streak = self._bump(st, "rest_brady", is_brady)
            if brady_streak >= self.persist_warn:
                findings.append(
                    DetectionExplanation(
                        rule_key="resting_bradycardia",
                        tier="critical" if packet.hr <= brady_floor - 6.0 else "warning",
                        signal="hr",
                        observed_value=round(packet.hr, 1),
                        baseline_ref=f"rest >= {brady_floor:.0f} bpm{bb_note}",
                        deviation_z=round((rest_hr - packet.hr) / max(rest_hr_std, 2.0), 2),
                        activity_context="rest",
                        title="Resting Bradycardia",
                        rationale=(
                            f"Resting HR dropped to {packet.hr:.0f} bpm (floor {brady_floor:.0f} bpm, "
                            f"baseline {rest_hr:.0f} bpm){bb_note}."
                        ),
                    )
                )
            self._bump(st, "exertional_tachy", False)
        elif state in ("walking", "exercise"):
            self._bump(st, "rest_tachy", False)
            self._bump(st, "rest_brady", False)
            cap_delta = self.bb_exertion_cap_delta if profile.beta_blocker else 18.0
            exertion_limit = max(act_hr + 3.4 * act_hr_std, profile.exercise_hr_peak + cap_delta)
            streak = self._bump(st, "exertional_tachy", packet.hr >= exertion_limit)
            if streak >= self.persist_warn + 1 and act_warm:
                findings.append(
                    DetectionExplanation(
                        rule_key="exertional_tachycardia",
                        tier="warning",
                        signal="hr",
                        observed_value=round(packet.hr, 1),
                        baseline_ref=f"{state} {act_hr:.1f} +/- {act_hr_std:.1f} bpm{bb_note}",
                        deviation_z=round(hr_z_act, 2),
                        activity_context=state,
                        title="Excessive Exertional Heart Rate",
                        rationale=(
                            f"Heart rate reached {packet.hr:.0f} bpm during {state}, "
                            f"exceeding personal {state} ceiling {exertion_limit:.0f} bpm{bb_note}."
                        ),
                    )
                )

        # 4. Abnormal Post-Exercise Heart-Rate Recovery (HRR, beta-blocker adjusted)
        hrr_min_drop = self.bb_hrr_min_drop if profile.beta_blocker else self.hrr_min_drop
        if state == "recovery" and st.recent_exercise_hr_peak is not None:
            drop = st.recent_exercise_hr_peak - packet.hr
            blunted = st.recovery_ticks >= 4 and drop < hrr_min_drop and packet.hr > rest_hr + 20.0
            hrr_streak = self._bump(st, "abnormal_hrr", blunted)
            if hrr_streak >= self.persist_warn:
                findings.append(
                    DetectionExplanation(
                        rule_key="abnormal_hr_recovery",
                        tier="warning",
                        signal="hr_recovery",
                        observed_value=round(drop, 1),
                        baseline_ref=f">= {hrr_min_drop:.0f} bpm drop from {st.recent_exercise_hr_peak:.0f}{bb_note}",
                        deviation_z=round((packet.hr - rest_hr) / max(rest_hr_std, 2.0), 2),
                        activity_context="recovery",
                        title="Abnormal Heart-Rate Recovery",
                        rationale=(
                            f"HR stayed at {packet.hr:.0f} bpm during post-exercise recovery "
                            f"(only {drop:.1f} bpm drop from peak {st.recent_exercise_hr_peak:.0f} bpm; "
                            f"expected >= {hrr_min_drop:.0f} bpm){bb_note}."
                        ),
                    )
                )
        else:
            self._bump(st, "abnormal_hrr", False)

        # 5. Fever Onset
        fever_crit = packet.temp_c >= self.temp_crit
        fever_warn = packet.temp_c >= self.temp_warn
        fever_streak = self._bump(st, "fever", fever_crit or fever_warn)
        if fever_streak >= self.persist_warn:
            z_temp = round((packet.temp_c - temp_ref) / max(temp_std, 0.15), 2)
            findings.append(
                DetectionExplanation(
                    rule_key="fever_onset",
                    tier="critical" if fever_crit else "warning",
                    signal="temp_c",
                    observed_value=round(packet.temp_c, 2),
                    baseline_ref=f"{temp_ref:.1f} C",
                    deviation_z=z_temp,
                    activity_context=state,
                    title="Elevated Temperature / Fever",
                    rationale=(
                        f"Body temperature reached {packet.temp_c:.2f} C "
                        f"(+{packet.temp_c - temp_ref:.2f} C vs personal baseline {temp_ref:.2f} C)."
                    ),
                )
            )

        # 6. Range-of-Motion (ROM) Decline during ReMotion Exercise
        if state == "exercise" and pose.rom_deg > 5.0:
            rom_ratio = pose.rom_deg / max(ex_rom_ref, 10.0)
            rom_low = rom_ratio < self.rom_drop_ratio
            rom_streak = self._bump(st, "rom_low", rom_low)
            if rom_streak >= self.persist_warn:
                z_rom = round((ex_rom_ref - pose.rom_deg) / max(ex_rom_std, 3.0), 2)
                findings.append(
                    DetectionExplanation(
                        rule_key="rom_decline",
                        tier="warning",
                        signal="rom_deg",
                        observed_value=round(pose.rom_deg, 1),
                        baseline_ref=f"{ex_rom_ref:.0f} deg ({pose.exercise_type})",
                        deviation_z=z_rom,
                        activity_context=f"exercise:{pose.exercise_type}",
                        title="Range of Motion Decline",
                        rationale=(
                            f"Active ROM fell to {pose.rom_deg:.1f} deg ({rom_ratio:.0%} of "
                            f"personal target {ex_rom_ref:.0f} deg) during {pose.exercise_type}."
                        ),
                    )
                )
        else:
            self._bump(st, "rom_low", False)

        # 7. Blood Pressure Safety Bounds (systolic + diastolic, activity-conditioned at warning level)
        bp_crit = (
            packet.systolic_bp >= self.bp_sys_crit_high
            or packet.systolic_bp <= self.bp_sys_crit_low
            or packet.diastolic_bp >= self.bp_dia_crit_high
            or packet.diastolic_bp <= self.bp_dia_crit_low
        )
        bp_rest_high = state == "rest" and (
            packet.systolic_bp >= self.bp_sys_warn_high
            or packet.diastolic_bp >= self.bp_dia_warn_high
        )
        bp_streak = self._bump(st, "bp_bound", bp_crit or bp_rest_high)
        if bp_crit or bp_streak >= self.persist_warn + 1:
            bp_sig = (
                "diastolic_bp"
                if (
                    packet.diastolic_bp >= self.bp_dia_warn_high
                    or packet.diastolic_bp <= self.bp_dia_crit_low
                )
                and packet.systolic_bp < self.bp_sys_warn_high
                and packet.systolic_bp > self.bp_sys_crit_low
                else "systolic_bp"
            )
            findings.append(
                DetectionExplanation(
                    rule_key="blood_pressure_abnormal",
                    tier="critical" if bp_crit else "warning",
                    signal=bp_sig,
                    observed_value=round(
                        packet.diastolic_bp if bp_sig == "diastolic_bp" else packet.systolic_bp, 1
                    ),
                    baseline_ref=f"{profile.resting_sbp:.0f}/{profile.resting_dbp:.0f} mmHg ({packet.sensor_health.bp_source})",
                    deviation_z=round(
                        max(
                            abs(packet.systolic_bp - profile.resting_sbp) / 6.5,
                            abs(packet.diastolic_bp - profile.resting_dbp) / 4.5,
                        ),
                        2,
                    ),
                    activity_context=state,
                    title="Abnormal Blood Pressure",
                    rationale=(
                        f"Blood pressure {packet.systolic_bp:.0f}/{packet.diastolic_bp:.0f} mmHg "
                        f"breached safety threshold during {state} (source: {packet.sensor_health.bp_source})."
                    ),
                )
            )

        # 7b. Standalone Resting Respiratory Rate (tachypnea / bradypnea)
        if state == "rest" and st.ticks_since_active >= 4:
            rr_crit = packet.rr >= self.rr_crit_high or packet.rr <= self.rr_crit_low
            rr_warn = packet.rr >= self.rr_warn_high or packet.rr <= self.rr_warn_low
            rr_streak = self._bump(st, "rr_abnormal", rr_crit or rr_warn)
            if rr_streak >= self.persist_warn and (packet.rr >= rr_ref + 4.0 or packet.rr <= rr_ref - 4.0 or rr_crit):
                kind = "Tachypnea" if packet.rr >= self.rr_warn_high else "Bradypnea"
                findings.append(
                    DetectionExplanation(
                        rule_key="respiratory_rate_abnormal",
                        tier="critical" if rr_crit else "warning",
                        signal="rr",
                        observed_value=round(packet.rr, 1),
                        baseline_ref=f"rest {rr_ref:.1f} +/- {rr_std:.1f} br/min",
                        deviation_z=round((packet.rr - rr_ref) / max(rr_std, 1.5), 2),
                        activity_context="rest",
                        title=f"Resting {kind}",
                        rationale=(
                            f"Resting respiratory rate is {packet.rr:.1f} br/min "
                            f"(baseline {rr_ref:.1f} br/min). Note: PPG-derived RR estimates require IMU stillness."
                        ),
                    )
                )
        else:
            self._bump(st, "rr_abnormal", False)

        # 8. Multi-signal directional CUSUM drift (steady rest state only, after transition settling)
        if rest_warm and state == "rest" and st.ticks_since_active >= 4 and gap_created is None:
            z_temp_pos = (packet.temp_c - temp_ref) / max(temp_std, 0.2)
            z_spo2_drop = (rest_spo2 - packet.spo2) / max(rest_spo2_std, 0.9)
            z_rr_pos = (packet.rr - rr_ref) / max(rr_std, 1.5)
            z_hr_pos = (packet.hr - act_hr) / max(act_hr_std, 4.5)

            c_temp = self._update_directional_cusum(st, "temp_c", z_temp_pos)
            c_spo2 = self._update_directional_cusum(st, "spo2", z_spo2_drop)
            c_rr = self._update_directional_cusum(st, "rr", z_rr_pos)
            c_hr = self._update_directional_cusum(st, "hr", z_hr_pos)
            breached = [
                (name, val, obs)
                for name, val, obs in (
                    ("temp_c", c_temp, packet.temp_c),
                    ("spo2", c_spo2, packet.spo2),
                    ("rr", c_rr, packet.rr),
                    ("hr", c_hr, packet.hr),
                )
                if val >= self.cusum_h
            ]
            # Fire explicit CUSUM drift alert if >=2 clinical risk axes drift concurrently
            if len(breached) >= 2:
                lead_name, lead_c, lead_obs = max(breached, key=lambda x: x[1])
                findings.append(
                    DetectionExplanation(
                        rule_key="cusum_drift",
                        tier="warning",
                        signal=",".join(b[0] for b in breached),
                        observed_value=round(lead_obs, 2),
                        baseline_ref=f"CUSUM <= {self.cusum_h:.1f}",
                        deviation_z=round(lead_c, 2),
                        activity_context=state,
                        title="Sustained Multi-Vital Drift (CUSUM)",
                        rationale=(
                            f"Persistent clinical CUSUM shift across "
                            f"{', '.join(b[0] for b in breached)} (peak CUSUM={lead_c:.1f}) "
                            f"during {state} indicates early deterioration drift."
                        ),
                    )
                )

        st.prev_hr = packet.hr

        # 9. Secondary Isolation Forest check (corroboration + optional standalone info outlier)
        clinical_findings = [f for f in findings if f.rule_key not in MAINTENANCE_RULES]
        iso_hit = self._maybe_update_isolation_forest(
            st,
            packet,
            rest_hr=profile.resting_hr,
            is_normal_tick=(len(clinical_findings) == 0 and rest_warm and gap_created is None),
        )
        if iso_hit is not None:
            if len(clinical_findings) > 0:
                findings.append(iso_hit)
            elif (
                self.iso_standalone_enabled
                and st.streaks.get("iso_forest", 0) >= self.iso_standalone_streak
                and gap_created is None
            ):
                findings.append(
                    iso_hit.model_copy(
                        update={
                            "title": "Unusual Multivariate Pattern",
                            "rationale": (
                                f"Standalone Isolation Forest flagged sustained unusual joint vitals "
                                f"({st.streaks.get('iso_forest', 0)} consecutive ticks, score {iso_hit.observed_value:.3f}) "
                                f"during {state}. Review context before acting."
                            ),
                        }
                    )
                )

        return findings

    def evaluate_adaptive_global_percentile(
        self,
        profile: PatientProfile,
        packet: TelemetryPacket,
        baselines: Dict[str, BaselineBand],
    ) -> List[DetectionExplanation]:
        """
        Second ablation comparator: adapts a single activity-blind 95th-percentile HR
        ceiling across all states, plus resting SpO2/Temp/BP rules. Stronger than naive
        static thresholds, yet still blind to whether elevated HR occurs at rest vs exercise.
        """
        if packet.signal_quality < self.min_quality:
            return []
        st = self._states[f"__adaptive__{profile.patient_id}"]
        hist = st.global_hr_history
        results: List[DetectionExplanation] = []

        if len(hist) >= 24:
            p95 = float(np.percentile(np.asarray(hist, dtype=float), 95))
            if packet.hr > p95 + 2.0:
                results.append(
                    DetectionExplanation(
                        rule_key="resting_tachycardia",
                        tier="warning",
                        signal="hr",
                        observed_value=round(packet.hr, 1),
                        baseline_ref=f"global p95={p95:.1f} bpm",
                        deviation_z=round((packet.hr - p95) / 5.0, 2),
                        activity_context="ignored",
                        title="HR Above Adaptive Global 95th Percentile",
                        rationale=f"HR {packet.hr:.0f} bpm exceeded activity-blind p95 ({p95:.0f} bpm).",
                    )
                )
        hist.append(packet.hr)

        rest_spo2, rest_spo2_std, _ = self.baselines.resolve_reference(
            profile, baselines, "rest", "spo2"
        )
        if packet.spo2 <= self.spo2_warn or (rest_spo2 - packet.spo2) >= self.spo2_rapid_drop:
            results.append(
                DetectionExplanation(
                    rule_key="spo2_desaturation",
                    tier="critical" if packet.spo2 <= self.spo2_crit else "warning",
                    signal="spo2",
                    observed_value=round(packet.spo2, 1),
                    baseline_ref=f"{rest_spo2:.1f}%",
                    deviation_z=round((rest_spo2 - packet.spo2) / max(rest_spo2_std, 0.5), 2),
                    activity_context="ignored",
                    title="SpO2 Below Threshold",
                    rationale=f"SpO2={packet.spo2:.1f}%",
                )
            )
        if packet.temp_c >= self.temp_warn:
            results.append(
                DetectionExplanation(
                    rule_key="fever_onset",
                    tier="critical" if packet.temp_c >= self.temp_crit else "warning",
                    signal="temp_c",
                    observed_value=round(packet.temp_c, 2),
                    baseline_ref=f"{self.temp_warn:.1f} C",
                    deviation_z=round((packet.temp_c - profile.resting_temp_c) / 0.2, 2),
                    activity_context="ignored",
                    title="Temperature Above Threshold",
                    rationale=f"Temp={packet.temp_c:.2f} C",
                )
            )
        return results

    def evaluate_context_blind(
        self,
        profile: PatientProfile,
        packet: TelemetryPacket,
        baselines: Dict[str, BaselineBand],
    ) -> List[DetectionExplanation]:
        """
        Ablation comparator: evaluates vitals purely against resting baselines & static
        thresholds while ignoring pose/activity state (walking, exercise, recovery, ROM, falls).
        """
        if packet.signal_quality < self.min_quality:
            return []

        rest_hr, rest_hr_std, rest_warm = self.baselines.resolve_reference(
            profile, baselines, "rest", "hr"
        )
        rest_spo2, rest_spo2_std, _ = self.baselines.resolve_reference(
            profile, baselines, "rest", "spo2"
        )
        temp_ref, temp_std, _ = self.baselines.resolve_reference(
            profile, baselines, "rest", "temp_c"
        )
        results: List[DetectionExplanation] = []

        # Context-blind HR treats EVERY elevated HR identically as tachycardia (false alarms on exercise!)
        z_hr = (packet.hr - rest_hr) / max(rest_hr_std, 2.0)
        if (rest_warm and z_hr >= self.z_warn) or packet.hr >= profile.resting_hr + 22.0:
            results.append(
                DetectionExplanation(
                    rule_key="resting_tachycardia",
                    tier="critical" if z_hr >= self.z_crit else "warning",
                    signal="hr",
                    observed_value=round(packet.hr, 1),
                    baseline_ref=f"global rest {rest_hr:.1f} bpm",
                    deviation_z=round(z_hr, 2),
                    activity_context="ignored",
                    title="Heart Rate Above Resting Threshold",
                    rationale=(
                        f"Context-blind detector saw HR {packet.hr:.0f} bpm vs resting {rest_hr:.0f} bpm "
                        f"without checking activity state."
                    ),
                )
            )

        if packet.spo2 <= self.spo2_warn or (rest_spo2 - packet.spo2) >= self.spo2_rapid_drop:
            results.append(
                DetectionExplanation(
                    rule_key="spo2_desaturation",
                    tier="critical" if packet.spo2 <= self.spo2_crit else "warning",
                    signal="spo2",
                    observed_value=round(packet.spo2, 1),
                    baseline_ref=f"{rest_spo2:.1f}%",
                    deviation_z=round((rest_spo2 - packet.spo2) / max(rest_spo2_std, 0.5), 2),
                    activity_context="ignored",
                    title="SpO2 Below Threshold",
                    rationale=f"SpO2={packet.spo2:.1f}%",
                )
            )

        if packet.temp_c >= self.temp_warn:
            results.append(
                DetectionExplanation(
                    rule_key="fever_onset",
                    tier="critical" if packet.temp_c >= self.temp_crit else "warning",
                    signal="temp_c",
                    observed_value=round(packet.temp_c, 2),
                    baseline_ref=f"{temp_ref:.1f} C",
                    deviation_z=round((packet.temp_c - temp_ref) / max(temp_std, 0.2), 2),
                    activity_context="ignored",
                    title="Temperature Above Threshold",
                    rationale=f"Temp={packet.temp_c:.2f} C",
                )
            )

        if packet.systolic_bp >= self.bp_sys_warn_high or packet.systolic_bp <= self.bp_sys_crit_low:
            results.append(
                DetectionExplanation(
                    rule_key="blood_pressure_abnormal",
                    tier="critical" if packet.systolic_bp >= self.bp_sys_crit_high else "warning",
                    signal="systolic_bp",
                    observed_value=round(packet.systolic_bp, 1),
                    baseline_ref=f"{profile.resting_sbp:.0f} mmHg",
                    deviation_z=round(abs(packet.systolic_bp - profile.resting_sbp) / 6.5, 2),
                    activity_context="ignored",
                    title="Systolic BP Outside Resting Bound",
                    rationale=f"SBP={packet.systolic_bp:.0f} mmHg",
                )
            )
        return results
