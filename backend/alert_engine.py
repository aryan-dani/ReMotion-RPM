from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from backend.detectors import MAINTENANCE_RULES, compute_news2_reference
from backend.storage import RPMStorage
from shared.schemas import (
    AlertRecord,
    AlertTier,
    DetectionExplanation,
    ForecastResult,
    PatientProfile,
    TelemetryPacket,
)

RULE_BASE_POINTS: Dict[str, int] = {
    "fall_detected": 58,
    "spo2_desaturation": 44,
    "resting_tachycardia": 34,
    "resting_bradycardia": 36,
    "exertional_tachycardia": 28,
    "abnormal_hr_recovery": 30,
    "respiratory_rate_abnormal": 32,
    "fever_onset": 34,
    "rom_decline": 26,
    "blood_pressure_abnormal": 38,
    "cusum_drift": 30,
    "early_deterioration_trend": 28,
    "device_offline_too_long": 24,
    "sensor_detached": 12,
    "battery_low": 10,
    "isolation_forest_multivariate": 16,
}

TIER_ORDER: Dict[AlertTier, int] = {"info": 0, "warning": 1, "critical": 2}


class AlertEngine:
    """
    Combines detections and forecasts into prioritized, explainable alerts with:
    - Multi-signal escalation (e.g. fall + low SpO2 -> critical)
    - Cooldown-based deduplication
    - Clean-streak auto-resolution
    - Device offline watchdog alerts
    - Clinician acknowledge / resolve lifecycle
    """

    def __init__(self, storage: RPMStorage, cfg: Dict[str, Any]) -> None:
        self.storage = storage
        self.cfg = cfg
        acfg = cfg["alerts"]
        self.cooldown_map: Dict[AlertTier, float] = {
            "critical": float(acfg["cooldown_critical_s"]),
            "warning": float(acfg["cooldown_warning_s"]),
            "info": float(acfg["cooldown_info_s"]),
        }
        self.auto_resolve_streak = int(acfg["auto_resolve_clean_streak"])
        self.offline_timeout_s = float(acfg["device_offline_timeout_s"])
        self.min_quality = float(cfg["baselines"]["min_signal_quality"])

        # (patient_id, rule_key) -> AlertRecord (cache of open alerts)
        self._open_alerts: Dict[Tuple[str, str], AlertRecord] = {}
        # (patient_id, rule_key) -> consecutive clean readings count
        self._clean_streaks: Dict[Tuple[str, str], int] = defaultdict(int)
        self._loaded = False

    def _load_open_alerts(self) -> None:
        if self._loaded:
            return
        for alert in self.storage.list_alerts(limit=500):
            if alert.status in ("active", "acknowledged"):
                self._open_alerts[(alert.patient_id, alert.rule_key)] = alert
        self._loaded = True

    def reset(self) -> None:
        self._open_alerts.clear()
        self._clean_streaks.clear()
        self._loaded = True

    def _cooldown_for(self, tier: AlertTier) -> float:
        return self.cooldown_map.get(tier, 45.0)

    def _compose_risk_score(
        self,
        rule_keys: List[str],
        tiers: List[AlertTier],
        forecast: Optional[ForecastResult],
    ) -> int:
        if not rule_keys:
            return forecast.early_warning_score if forecast else 0
        primary = max(RULE_BASE_POINTS.get(k, 22) for k in rule_keys)
        if any(t == "critical" for t in tiers):
            primary = max(primary, 68)
        distinct_domains = len(set(rule_keys))
        synergy = min(28, (distinct_domains - 1) * 16)
        ews_bonus = int(round((forecast.early_warning_score if forecast else 0) * 0.22))
        return max(0, min(100, primary + synergy + ews_bonus))

    def process_detections(
        self,
        profile: PatientProfile,
        packet: TelemetryPacket,
        detections: List[DetectionExplanation],
        forecast: Optional[ForecastResult] = None,
    ) -> List[AlertRecord]:
        self._load_open_alerts()
        now_ts = packet.timestamp
        updated: List[AlertRecord] = []

        all_signals = list(detections)
        if (
            forecast is not None
            and forecast.deterioration_flag
            and not any(d.rule_key in ("cusum_drift", "fever_onset", "spo2_desaturation") for d in all_signals)
        ):
            all_signals.append(
                DetectionExplanation(
                    rule_key="early_deterioration_trend",
                    tier="warning",
                    signal="trend_forecast",
                    observed_value=float(forecast.early_warning_score),
                    baseline_ref=f"EWS < {self.cfg['forecaster']['deterioration_ews_threshold']}",
                    deviation_z=round(forecast.early_warning_score / 20.0, 2),
                    activity_context=packet.pose_context.activity_state,
                    title="Early Multi-Vital Deterioration Trend",
                    rationale="; ".join(forecast.notes),
                )
            )

        # Auto-resolve device offline watchdog as soon as live telemetry resumes cleanly
        offline_key = (profile.patient_id, "device_offline_too_long")
        if offline_key in self._open_alerts:
            off_alert = self._open_alerts.pop(offline_key)
            if off_alert.status == "active":
                resolved = off_alert.model_copy(
                    update={"status": "auto_resolved", "updated_at": now_ts}
                )
                updated.append(resolved)

        # Separate hardware maintenance signals from clinical escalation so loose strap
        # or low battery never falsely escalates into a CRITICAL medical emergency.
        news2_score = compute_news2_reference(packet)
        signal_map: Dict[str, DetectionExplanation] = {}
        for det in all_signals:
            existing = signal_map.get(det.rule_key)
            if existing is None or TIER_ORDER[det.tier] > TIER_ORDER[existing.tier]:
                signal_map[det.rule_key] = det

        maint_keys = [k for k in signal_map.keys() if k in MAINTENANCE_RULES]
        clinical_rules = [
            k
            for k in signal_map.keys()
            if k not in MAINTENANCE_RULES and k != "isolation_forest_multivariate"
        ]
        active_keys: set[str] = set()

        for mkey in maint_keys:
            mdet = signal_map[mkey]
            active_keys.add(mkey)
            m_alert = self._upsert_alert(
                profile,
                mdet,
                now_ts,
                risk_score=RULE_BASE_POINTS.get(mkey, 12),
                breakdown=[f"{mdet.signal}={mdet.observed_value} vs {mdet.baseline_ref} (maintenance)"],
                news2_score=news2_score,
                is_maintenance=True,
            )
            if m_alert is not None:
                updated.append(m_alert)

        if len(clinical_rules) >= 2:
            tiers = [signal_map[k].tier for k in clinical_rules]
            escalated_tier: AlertTier = "critical"
            risk_score = self._compose_risk_score(clinical_rules, tiers, forecast)
            breakdown = [
                f"{signal_map[k].title}: {signal_map[k].rationale}"
                for k in clinical_rules
            ]
            composite = DetectionExplanation(
                rule_key="multi_signal_escalation",
                tier=escalated_tier,
                signal="+".join(clinical_rules),
                observed_value=float(len(clinical_rules)),
                baseline_ref="single isolated signal",
                deviation_z=max(signal_map[k].deviation_z for k in clinical_rules),
                activity_context=packet.pose_context.activity_state,
                title=f"Critical Multi-Signal Escalation ({' + '.join(clinical_rules)})",
                rationale=" | ".join(breakdown),
            )
            alert = self._upsert_alert(
                profile,
                composite,
                now_ts,
                risk_score,
                breakdown,
                news2_score=news2_score,
                is_maintenance=False,
            )
            if alert is not None:
                updated.append(alert)
            active_keys.add("multi_signal_escalation")
        elif len(clinical_rules) == 1:
            rule_key = clinical_rules[0]
            det = signal_map[rule_key]
            active_keys.add(rule_key)
            risk_score = self._compose_risk_score(
                clinical_rules, [det.tier], forecast
            )
            breakdown = [
                f"{det.signal}={det.observed_value} vs {det.baseline_ref} (z={det.deviation_z}, context={det.activity_context})"
            ]
            if "isolation_forest_multivariate" in signal_map:
                iso = signal_map["isolation_forest_multivariate"]
                breakdown.append(f"IsolationForest corroboration score={iso.observed_value}")
            alert = self._upsert_alert(
                profile,
                det,
                now_ts,
                risk_score,
                breakdown,
                news2_score=news2_score,
                is_maintenance=False,
            )
            if alert is not None:
                updated.append(alert)
        elif "isolation_forest_multivariate" in signal_map:
            iso = signal_map["isolation_forest_multivariate"]
            active_keys.add("isolation_forest_multivariate")
            alert = self._upsert_alert(
                profile,
                iso,
                now_ts,
                risk_score=RULE_BASE_POINTS["isolation_forest_multivariate"],
                breakdown=[
                    f"{iso.signal}={iso.observed_value} vs {iso.baseline_ref} (standalone info)"
                ],
                news2_score=news2_score,
                is_maintenance=False,
            )
            if alert is not None:
                updated.append(alert)

        # Update clean streaks & auto-resolve inactive open alerts on good-quality packets
        for (pid, rkey), open_alert in list(self._open_alerts.items()):
            if pid != profile.patient_id or rkey == "device_offline_too_long":
                continue
            if packet.signal_quality < self.min_quality and not open_alert.is_maintenance:
                continue
            if rkey in active_keys:
                self._clean_streaks[(pid, rkey)] = 0
            else:
                required_streak = (
                    self.auto_resolve_streak + 2
                    if rkey in ("cusum_drift", "early_deterioration_trend")
                    else self.auto_resolve_streak
                )
                self._clean_streaks[(pid, rkey)] += 1
                if (
                    self._clean_streaks[(pid, rkey)] >= required_streak
                    and open_alert.status == "active"
                ):
                    resolved = open_alert.model_copy(
                        update={"status": "auto_resolved", "updated_at": now_ts}
                    )
                    self._open_alerts.pop((pid, rkey), None)
                    self._clean_streaks.pop((pid, rkey), None)
                    updated.append(resolved)

        return updated

    def _upsert_alert(
        self,
        profile: PatientProfile,
        det: DetectionExplanation,
        ts: datetime,
        risk_score: int,
        breakdown: List[str],
        news2_score: Optional[int] = None,
        is_maintenance: bool = False,
    ) -> Optional[AlertRecord]:
        key = (profile.patient_id, det.rule_key)
        self._clean_streaks[key] = 0
        existing = self._open_alerts.get(key)

        if existing is None:
            record = AlertRecord(
                alert_id=f"alt-{uuid.uuid4().hex[:10]}",
                patient_id=profile.patient_id,
                patient_name=profile.name,
                tier=det.tier,
                status="active",
                rule_key=det.rule_key,
                title=det.title,
                explanation=det.rationale,
                signal_breakdown=breakdown,
                risk_score=risk_score,
                activity_context=det.activity_context,
                created_at=ts,
                updated_at=ts,
                occurrences=1,
                suppressed_duplicates=0,
                news2_score=news2_score,
                is_maintenance=is_maintenance,
            )
            self._open_alerts[key] = record
            return record

        # Existing open (active or acknowledged) alert: deduplicate & enforce cooldown
        elapsed = (ts - existing.updated_at).total_seconds()
        tier_escalated = TIER_ORDER[det.tier] > TIER_ORDER[existing.tier]
        cooldown = self._cooldown_for(existing.tier)

        if not tier_escalated and elapsed < cooldown:
            suppressed = existing.model_copy(
                update={
                    "suppressed_duplicates": existing.suppressed_duplicates + 1,
                    "risk_score": max(existing.risk_score, risk_score),
                    "news2_score": news2_score if news2_score is not None else existing.news2_score,
                }
            )
            self._open_alerts[key] = suppressed
            return suppressed

        upgraded_tier = det.tier if tier_escalated else existing.tier
        updated = existing.model_copy(
            update={
                "tier": upgraded_tier,
                "title": det.title,
                "explanation": det.rationale,
                "signal_breakdown": breakdown,
                "risk_score": max(existing.risk_score, risk_score),
                "activity_context": det.activity_context,
                "updated_at": ts,
                "occurrences": existing.occurrences + 1,
                "news2_score": news2_score if news2_score is not None else existing.news2_score,
            }
        )
        self._open_alerts[key] = updated
        return updated

    def check_offline_watchdogs(
        self,
        now_ts: datetime,
        offline_overrides: Optional[Dict[str, datetime]] = None,
    ) -> List[AlertRecord]:
        """Raises or updates 'device_offline_too_long' alerts for silent wearables."""
        self._load_open_alerts()
        raised: List[AlertRecord] = []
        overrides = offline_overrides or {}

        for profile in self.storage.list_patients():
            last_seen, _ = self.storage.get_patient_sync_meta(profile.patient_id)
            ref_ts = overrides.get(profile.patient_id) or last_seen
            if ref_ts is None:
                continue
            silence_s = (now_ts - ref_ts).total_seconds()
            if silence_s < self.offline_timeout_s:
                continue

            key = (profile.patient_id, "device_offline_too_long")
            det = DetectionExplanation(
                rule_key="device_offline_too_long",
                tier="warning" if silence_s < self.offline_timeout_s * 3 else "critical",
                signal="connectivity",
                observed_value=round(silence_s, 1),
                baseline_ref=f"sync <= {self.offline_timeout_s:.0f}s",
                deviation_z=round(silence_s / max(self.offline_timeout_s, 1.0), 1),
                activity_context="offline",
                title="Device Offline Too Long",
                rationale=(
                    f"No telemetry received from {profile.device_id} for {silence_s:.0f}s "
                    f"(threshold {self.offline_timeout_s:.0f}s). Edge buffer may be queuing data."
                ),
            )
            alert = self._upsert_alert(
                profile,
                det,
                now_ts,
                risk_score=RULE_BASE_POINTS["device_offline_too_long"] + (15 if silence_s > 60 else 0),
                breakdown=[f"silence={silence_s:.1f}s (device={profile.device_id})"],
                is_maintenance=True,
            )
            if alert is not None:
                self.storage.save_alert(alert)
                raised.append(alert)
        return raised

    def acknowledge(self, alert_id: str, clinician: str = "Clinician") -> Optional[AlertRecord]:
        self._load_open_alerts()
        alerts = self.storage.list_alerts(limit=500)
        target = next((a for a in alerts if a.alert_id == alert_id), None)
        if target is None:
            return None
        updated = target.model_copy(
            update={
                "status": "acknowledged",
                "acknowledged_by": clinician,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        self.storage.save_alert(updated)
        self._open_alerts[(updated.patient_id, updated.rule_key)] = updated
        return updated

    def resolve(
        self, alert_id: str, clinician: str = "Clinician", note: Optional[str] = None
    ) -> Optional[AlertRecord]:
        self._load_open_alerts()
        alerts = self.storage.list_alerts(limit=500)
        target = next((a for a in alerts if a.alert_id == alert_id), None)
        if target is None:
            return None
        clean_note = note.strip() if note and note.strip() else target.resolution_note
        updated = target.model_copy(
            update={
                "status": "resolved",
                "resolved_by": clinician,
                "resolution_note": clean_note,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        self.storage.save_alert(updated)
        self._open_alerts.pop((updated.patient_id, updated.rule_key), None)
        return updated
