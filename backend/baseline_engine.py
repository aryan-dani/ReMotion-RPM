from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from backend.storage import RPMStorage
from shared.schemas import BaselineBand, PatientProfile, TelemetryPacket

METRICS: Tuple[str, ...] = (
    "hr",
    "spo2",
    "temp_c",
    "rr",
    "systolic_bp",
    "diastolic_bp",
    "rom_deg",
)

SUPPORTED_REGIMES = {"rest", "walking", "exercise"}


def _extract_metric(packet: TelemetryPacket, metric: str) -> float:
    if metric == "rom_deg":
        return float(packet.pose_context.rom_deg)
    return float(getattr(packet, metric))


class BaselineEngine:
    """
    Learns per-patient, activity-conditioned personal baselines using a Median/MAD warm-up
    window followed by slow quality-filtered EWMA adaptation anchored against drift absorption.
    """

    def __init__(self, storage: RPMStorage, cfg: Dict[str, Any]) -> None:
        self.storage = storage
        self.cfg = cfg
        bcfg = cfg["baselines"]
        self.warmup_samples = int(bcfg["warmup_samples_per_regime"])
        self.ewma_alpha = float(bcfg["ewma_alpha"])
        self.adaptation_max_z = float(bcfg["adaptation_max_z"])
        self.min_quality = float(bcfg["min_signal_quality"])
        self.mad_floors: Dict[str, float] = {
            k: float(v) for k, v in bcfg["mad_floors"].items()
        }

        # patient_id -> regime -> metric -> warmup sample values
        self._warmup_buffers: Dict[str, Dict[str, Dict[str, List[float]]]] = defaultdict(
            lambda: defaultdict(lambda: defaultdict(list))
        )
        # In-memory cache of BaselineBands to avoid repeated JSON deserialization per tick
        self._bands: Dict[str, Dict[str, BaselineBand]] = {}

    def _ensure_loaded(self, patient_id: str) -> Dict[str, BaselineBand]:
        if patient_id not in self._bands:
            self._bands[patient_id] = self.storage.get_baselines(patient_id)
        return self._bands[patient_id]

    def get_bands(self, patient_id: str) -> Dict[str, BaselineBand]:
        return dict(self._ensure_loaded(patient_id))

    def _compute_stats(self, values: List[float], metric: str) -> Dict[str, float]:
        arr = np.asarray(values, dtype=float)
        med = float(np.median(arr))
        raw_mad = float(np.median(np.abs(arr - med)))
        scaled_mad = 1.4826 * raw_mad
        std = max(self.mad_floors.get(metric, 1.0), scaled_mad)
        return {
            "median": round(med, 3),
            "mad": round(raw_mad, 3),
            "ewma": round(med, 3),
            "std": round(std, 3),
        }

    def update(self, profile: PatientProfile, packet: TelemetryPacket) -> Dict[str, BaselineBand]:
        bands = self._ensure_loaded(profile.patient_id)
        regime = packet.pose_context.activity_state

        # Never adapt baselines during degraded sensor quality, falls, or cooldown recovery
        if (
            packet.signal_quality < self.min_quality
            or packet.pose_context.fall_detected
            or regime not in SUPPORTED_REGIMES
        ):
            return dict(bands)

        band = bands.get(regime)
        if band is None:
            buf = self._warmup_buffers[profile.patient_id][regime]
            for m in METRICS:
                buf[m].append(_extract_metric(packet, m))
            sample_count = len(buf["hr"])
            stats = {m: self._compute_stats(buf[m], m) for m in METRICS}
            warmed_up = sample_count >= self.warmup_samples
            band = BaselineBand(
                regime=regime,
                sample_count=sample_count,
                warmed_up=warmed_up,
                stats=stats,
            )
            bands[regime] = band
            if warmed_up or sample_count % 5 == 0:
                self.storage.save_baseline(profile.patient_id, band, packet.timestamp)
            return dict(bands)

        if not band.warmed_up:
            buf = self._warmup_buffers[profile.patient_id][regime]
            # Rehydrate warmup list if reloaded from cold storage mid-warmup
            if len(buf["hr"]) < band.sample_count:
                for m in METRICS:
                    if not buf[m]:
                        buf[m].extend([band.stats[m]["median"]] * band.sample_count)
            for m in METRICS:
                buf[m].append(_extract_metric(packet, m))
            sample_count = len(buf["hr"])
            stats = {m: self._compute_stats(buf[m], m) for m in METRICS}
            warmed_up = sample_count >= self.warmup_samples
            updated = BaselineBand(
                regime=regime,
                sample_count=sample_count,
                warmed_up=warmed_up,
                stats=stats,
            )
            bands[regime] = updated
            if warmed_up or sample_count % 5 == 0:
                self.storage.save_baseline(profile.patient_id, updated, packet.timestamp)
            return dict(bands)

        # Warmed up: check across core primary vitals before adapting EWMA so gradual
        # multi-signal clinical deterioration cannot silently pull the personal baseline away.
        primary_metrics = ("hr", "spo2", "temp_c", "rr")
        for pm in primary_metrics:
            val = _extract_metric(packet, pm)
            st = band.stats[pm]
            z_anchor = abs(val - st["median"]) / max(st["std"], 1e-4)
            if z_anchor >= self.adaptation_max_z:
                return dict(bands)

        new_stats: Dict[str, Dict[str, float]] = {}
        for m in METRICS:
            val = _extract_metric(packet, m)
            st = band.stats[m]
            med = st["median"]
            std = st["std"]
            z_anchor = abs(val - med) / max(std, 1e-4)
            next_ewma = st["ewma"]
            if z_anchor < self.adaptation_max_z:
                candidate = self.ewma_alpha * val + (1.0 - self.ewma_alpha) * st["ewma"]
                # Anchor clamp: keep adaptive EWMA within 1.2 std of verified personal median
                if abs(candidate - med) <= 1.2 * std:
                    next_ewma = candidate
            new_stats[m] = {
                "median": med,
                "mad": st["mad"],
                "ewma": round(next_ewma, 3),
                "std": std,
            }

        updated = BaselineBand(
            regime=regime,
            sample_count=band.sample_count + 1,
            warmed_up=True,
            stats=new_stats,
        )
        bands[regime] = updated
        if updated.sample_count % 12 == 0:
            self.storage.save_baseline(profile.patient_id, updated, packet.timestamp)
        return dict(bands)

    def resolve_reference(
        self,
        profile: PatientProfile,
        bands: Dict[str, BaselineBand],
        regime: str,
        metric: str,
    ) -> Tuple[float, float, bool]:
        """Returns (reference_center, std, is_warmed_up) with profile-informed fallback prior."""
        lookup_regime = "rest" if regime not in SUPPORTED_REGIMES else regime
        band = bands.get(lookup_regime)
        if band is not None and band.warmed_up and metric in band.stats:
            st = band.stats[metric]
            return float(st["ewma"]), float(st["std"]), True

        # Cold-start profile-informed prior until regime warm-up completes
        floor = self.mad_floors.get(metric, 1.0)
        if metric == "hr":
            if lookup_regime == "exercise":
                return max(profile.resting_hr + 30.0, profile.exercise_hr_peak - 4.0), floor * 1.4, False
            if lookup_regime == "walking":
                return profile.resting_hr + 24.0, floor * 1.3, False
            return profile.resting_hr, floor, False
        if metric == "spo2":
            return profile.resting_spo2, floor, False
        if metric == "temp_c":
            return profile.resting_temp_c, floor, False
        if metric == "rr":
            if lookup_regime == "exercise":
                return profile.resting_rr + 8.5, floor, False
            if lookup_regime == "walking":
                return profile.resting_rr + 4.5, floor, False
            return profile.resting_rr, floor, False
        if metric == "systolic_bp":
            delta = 22.0 if lookup_regime == "exercise" else (12.0 if lookup_regime == "walking" else 0.0)
            return profile.resting_sbp + delta, floor, False
        if metric == "diastolic_bp":
            delta = 6.0 if lookup_regime == "exercise" else (3.0 if lookup_regime == "walking" else 0.0)
            return profile.resting_dbp + delta, floor, False
        if metric == "rom_deg":
            if lookup_regime == "exercise":
                return profile.target_rom_deg, floor, False
            if lookup_regime == "walking":
                return profile.target_rom_deg * 0.55, floor, False
            return 8.0, floor, False
        return 0.0, floor, False
