from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from backend.baseline_engine import BaselineEngine
from shared.schemas import BaselineBand, ForecastResult, PatientProfile, TelemetryPacket


def _holt_forecast(
    series: List[float],
    alpha: float,
    beta: float,
    horizon: int,
    damping: float = 0.85,
) -> Tuple[float, float]:
    """
    Damped Holt linear exponential smoothing returning (projected_value, trend_per_step).
    Uses Gardner-McKenzie trend damping so transient slopes do not extrapolate unrealistically.
    """
    n = len(series)
    if n == 0:
        return 0.0, 0.0
    if n == 1:
        return float(series[0]), 0.0

    level = float(series[0])
    trend = float(series[1] - series[0]) * 0.5
    for val in series[1:]:
        prev_level = level
        level = alpha * float(val) + (1.0 - alpha) * (prev_level + trend)
        trend = beta * (level - prev_level) + (1.0 - beta) * trend

    # Damp slight noise when series is very short
    if n < 8:
        trend *= 0.5
    if 0.0 < damping < 1.0:
        eff_horizon = sum(damping**k for k in range(1, horizon + 1))
    else:
        eff_horizon = float(horizon)
    projected = level + eff_horizon * trend
    return float(projected), float(trend)


class TrendForecaster:
    """
    Activity-filtered short-horizon forecaster combining Holt linear smoothing
    across resting vitals (HR, SpO2, Temp, RR) and active ReMotion exercise ROM.
    """

    def __init__(self, baseline_engine: BaselineEngine, cfg: Dict[str, Any]) -> None:
        self.baselines = baseline_engine
        self.cfg = cfg
        fcfg = cfg["forecaster"]
        dcfg = cfg["detectors"]
        self.window_size = int(fcfg["window_size"])
        self.alpha = float(fcfg["holt_alpha"])
        self.beta = float(fcfg["holt_beta"])
        self.damping = float(fcfg.get("holt_damping", 0.85))
        self.horizon = int(fcfg["horizon_steps"])
        self.configured_step_sec = float(fcfg.get("step_interval_sec", 2.0))
        self.display_time_scale_note = str(
            fcfg.get(
                "display_time_scale_note",
                "Accelerated demo: 12 steps = 24s sim time (maps to ~2h only at 10-min sampling)",
            )
        )
        self.ews_threshold = int(fcfg["deterioration_ews_threshold"])
        self.min_quality = float(cfg["baselines"]["min_signal_quality"])
        self.spo2_warn = float(dcfg["spo2_warn_floor"])
        self.temp_warn = float(dcfg["temp_warn_c"])

    def predict(
        self,
        profile: PatientProfile,
        history: List[TelemetryPacket],
        bands: Dict[str, BaselineBand],
    ) -> Optional[ForecastResult]:
        clean = [p for p in history if p.signal_quality >= self.min_quality and not p.pose_context.fall_detected]
        if len(clean) < 6:
            return None

        # Filter steady resting readings (exclude cooldown recovery where HR is elevated from exercise)
        rest_pkts = [
            p for p in clean if p.pose_context.activity_state == "rest"
        ][-self.window_size :]
        if len(rest_pkts) < 5:
            rest_pkts = clean[-min(len(clean), self.window_size) :]
        # Drop early cooldown ticks immediately following active recovery/exercise
        if len(rest_pkts) > 8:
            trimmed = []
            for idx, rp in enumerate(rest_pkts):
                if idx > 0 and (rp.hr - rest_pkts[idx - 1].hr) < -4.0 and rp.hr > profile.resting_hr + 12.0:
                    continue
                trimmed.append(rp)
            if len(trimmed) >= 6:
                rest_pkts = trimmed

        ex_pkts = [
            p
            for p in clean
            if p.pose_context.activity_state == "exercise" and p.pose_context.rom_deg > 5.0
        ][-self.window_size :]

        rest_hr_ref, rest_hr_std, _ = self.baselines.resolve_reference(profile, bands, "rest", "hr")
        rest_spo2_ref, rest_spo2_std, _ = self.baselines.resolve_reference(profile, bands, "rest", "spo2")
        rest_temp_ref, _, _ = self.baselines.resolve_reference(profile, bands, "rest", "temp_c")
        ex_rom_ref, _, _ = self.baselines.resolve_reference(profile, bands, "exercise", "rom_deg")

        hr_series = [p.hr for p in rest_pkts]
        spo2_series = [p.spo2 for p in rest_pkts]
        temp_series = [p.temp_c for p in rest_pkts]
        rr_series = [p.rr for p in rest_pkts]

        proj_hr, slope_hr = _holt_forecast(hr_series, self.alpha, self.beta, self.horizon, self.damping)
        proj_spo2, slope_spo2 = _holt_forecast(spo2_series, self.alpha, self.beta, self.horizon, self.damping)
        proj_temp, slope_temp = _holt_forecast(temp_series, self.alpha, self.beta, self.horizon, self.damping)
        proj_rr, slope_rr = _holt_forecast(rr_series, self.alpha, self.beta, self.horizon, self.damping)

        hr_floor = max(35.0, hr_series[-1] - 18.0)
        hr_ceil = min(210.0, hr_series[-1] + 35.0)
        proj_hr = float(np.clip(proj_hr, hr_floor, hr_ceil))
        proj_spo2 = float(np.clip(proj_spo2, 65.0, 100.0))
        proj_temp = float(np.clip(proj_temp, 34.0, 42.0))

        if ex_pkts:
            rom_series = [p.pose_context.rom_deg for p in ex_pkts]
            proj_rom, slope_rom = _holt_forecast(rom_series, self.alpha, self.beta, self.horizon, self.damping)
            proj_rom = float(np.clip(proj_rom, 0.0, 175.0))
            latest_rom = rom_series[-1]
        else:
            proj_rom = float(ex_rom_ref)
            slope_rom = 0.0
            latest_rom = float(ex_rom_ref)

        # Estimate step cadence (sec) for time-to-threshold computation
        if len(rest_pkts) >= 2:
            dts = [
                (rest_pkts[i].timestamp - rest_pkts[i - 1].timestamp).total_seconds()
                for i in range(1, len(rest_pkts))
            ]
            valid_dts = [d for d in dts if 0.5 <= d <= 60.0]
            step_sec = float(np.median(valid_dts)) if valid_dts else 2.0
        else:
            step_sec = 2.0

        # Early warning components (0-100 scale) driven by sustained direction + divergence
        notes: List[str] = []
        ews = 0.0
        candidate_ttt_steps: List[float] = []

        spo2_curr = spo2_series[-1]
        spo2_thresh = max(self.spo2_warn, rest_spo2_ref - 3.2)
        if slope_spo2 < -0.025 or (rest_spo2_ref - proj_spo2) >= 2.0:
            drop_severity = max(0.0, (rest_spo2_ref - min(spo2_curr, proj_spo2)) * 9.5)
            slope_severity = max(0.0, abs(slope_spo2) * 140.0) if slope_spo2 < 0 else 0.0
            ews += min(35.0, drop_severity + slope_severity)
            notes.append(f"SpO2 trending toward {proj_spo2:.1f}% (baseline {rest_spo2_ref:.1f}%)")
            if slope_spo2 < -0.02 and spo2_curr > spo2_thresh:
                steps_needed = (spo2_curr - spo2_thresh) / abs(slope_spo2)
                if 1.0 <= steps_needed <= 240.0:
                    candidate_ttt_steps.append(steps_needed)

        hr_curr = hr_series[-1]
        hr_thresh = rest_hr_ref + max(18.0, 2.7 * rest_hr_std)
        if slope_hr > 0.12 or (proj_hr - rest_hr_ref) >= 14.0:
            rise_sev = max(0.0, (max(hr_curr, proj_hr) - rest_hr_ref) * 1.1)
            ews += min(30.0, rise_sev)
            notes.append(f"Resting HR trending toward {proj_hr:.0f} bpm (baseline {rest_hr_ref:.0f} bpm)")
            if slope_hr > 0.08 and hr_curr < hr_thresh:
                steps_needed = (hr_thresh - hr_curr) / slope_hr
                if 1.0 <= steps_needed <= 240.0:
                    candidate_ttt_steps.append(steps_needed)

        temp_curr = temp_series[-1]
        if slope_temp > 0.008 or (proj_temp - rest_temp_ref) >= 0.45:
            temp_sev = max(0.0, (max(temp_curr, proj_temp) - rest_temp_ref) * 28.0)
            ews += min(28.0, temp_sev)
            notes.append(f"Temperature trending toward {proj_temp:.2f} C (baseline {rest_temp_ref:.2f} C)")
            if slope_temp > 0.005 and temp_curr < self.temp_warn:
                steps_needed = (self.temp_warn - temp_curr) / slope_temp
                if 1.0 <= steps_needed <= 240.0:
                    candidate_ttt_steps.append(steps_needed)

        if slope_rr > 0.05 and (proj_rr - profile.resting_rr) >= 3.0:
            ews += min(15.0, (proj_rr - profile.resting_rr) * 3.0)
            notes.append(f"Respiratory rate creeping to {proj_rr:.1f} br/min")

        if ex_pkts and proj_rom < ex_rom_ref * 0.78:
            ews += min(22.0, (ex_rom_ref - proj_rom) * 0.75)
            notes.append(f"Projected exercise ROM falling to {proj_rom:.1f} deg vs {ex_rom_ref:.0f} deg")

        ews_int = int(np.clip(round(ews), 0, 100))
        latest_pkt = clean[-1]
        is_recovered_now = (
            latest_pkt.pose_context.activity_state != "rest"
            and latest_pkt.spo2 >= rest_spo2_ref - 1.2
            and latest_pkt.temp_c <= rest_temp_ref + 0.4
        )
        deterioration_flag = (ews_int >= self.ews_threshold) and (not is_recovered_now)

        # Recovery score: high when ROM hits target and vital EWS is low
        rom_ratio = float(np.clip(latest_rom / max(ex_rom_ref, 10.0), 0.3, 1.15))
        recovery_score = float(np.clip(round(rom_ratio * 82.0 + 18.0 - ews_int * 0.55, 1), 0.0, 100.0))

        if deterioration_flag:
            trajectory = "deteriorating"
        elif slope_hr <= -0.15 or slope_rom >= 0.4:
            trajectory = "improving"
            if not notes:
                notes.append("Recovery trajectory steady with improving mobility/resting vitals.")
        else:
            trajectory = "stable"
            if not notes:
                notes.append("All monitored resting vitals and active ROM remain within personal bounds.")

        ttt_min: Optional[float] = None
        if candidate_ttt_steps:
            ttt_min = round((min(candidate_ttt_steps) * step_sec) / 60.0, 2)

        horizon_sim_sec = round(self.horizon * step_sec, 1)
        horizon_label = f"+{horizon_sim_sec:.0f}s sim, {self.horizon} steps"

        return ForecastResult(
            patient_id=profile.patient_id,
            computed_at=clean[-1].timestamp,
            trajectory=trajectory,  # type: ignore[arg-type]
            early_warning_score=ews_int,
            horizon_steps=self.horizon,
            horizon_sim_sec=horizon_sim_sec,
            horizon_label=horizon_label,
            mapped_horizon_note=self.display_time_scale_note,
            projected_hr=round(proj_hr, 1),
            projected_spo2=round(proj_spo2, 1),
            projected_temp=round(proj_temp, 2),
            projected_rom=round(proj_rom, 1),
            recovery_score=recovery_score,
            time_to_threshold_min=ttt_min,
            deterioration_flag=deterioration_flag,
            notes=notes[:4],
        )
