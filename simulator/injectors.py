from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Literal

ScenarioType = Literal[
    "spo2_desaturation",
    "resting_tachycardia",
    "resting_bradycardia",
    "tachypnea",
    "diastolic_hypertension",
    "fever_onset",
    "slow_multiday_deterioration",
    "abnormal_hr_recovery",
    "rom_decline",
    "fall_event",
    "sensor_dropout",
    "artifact_noise",
    "connectivity_outage",
]


@dataclass(frozen=True)
class InjectedEvent:
    event_id: str
    patient_id: str
    scenario: ScenarioType
    start_step: int
    end_step: int
    severity: str = "warning"
    outage_kind: Literal["short", "long", "repeated", "none"] = "none"


def build_benchmark_schedule() -> List[InjectedEvent]:
    """
    Deterministic suite spanning all 10 patient profiles and all 10 required scenario types,
    after a warm-up window (steps 0..44) so per-patient, per-regime baselines learn cleanly.
    """
    return [
        InjectedEvent("ev-tachy", "patient-01", "resting_tachycardia", 125, 145, "warning"),
        InjectedEvent("ev-spo2", "patient-02", "spo2_desaturation", 110, 128, "critical"),
        InjectedEvent("ev-hrr", "patient-03", "abnormal_hr_recovery", 78, 92, "warning"),
        InjectedEvent("ev-rom", "patient-04", "rom_decline", 172, 195, "warning"),
        InjectedEvent("ev-drift", "patient-05", "slow_multiday_deterioration", 120, 235, "warning"),
        InjectedEvent("ev-artifact", "patient-06", "artifact_noise", 130, 131, "info"),
        InjectedEvent("ev-fever", "patient-07", "fever_onset", 140, 175, "warning"),
        InjectedEvent("ev-dropout", "patient-08", "sensor_dropout", 135, 142, "info"),
        InjectedEvent("ev-fall", "patient-09", "fall_event", 160, 170, "critical"),
        # Connectivity outages across short, long, and repeated patterns
        InjectedEvent("ev-conn-short", "patient-01", "connectivity_outage", 180, 185, "info", "short"),
        InjectedEvent("ev-conn-long", "patient-10", "connectivity_outage", 140, 164, "warning", "long"),
        InjectedEvent("ev-conn-rep-1", "patient-02", "connectivity_outage", 175, 179, "info", "repeated"),
        InjectedEvent("ev-conn-rep-2", "patient-02", "connectivity_outage", 190, 195, "info", "repeated"),
    ]


def build_eval_schedule() -> List[InjectedEvent]:
    """
    Expanded evaluation schedule covering all 10 clinical scenarios (including beta-blocker
    bradycardia, resting tachypnea, and diastolic hypertension) plus artifacts, dropouts,
    and connectivity outages with non-overlapping windows.
    """
    base = list(build_benchmark_schedule())
    base.extend(
        [
            InjectedEvent("ev-brady", "patient-08", "resting_bradycardia", 195, 212, "warning"),
            InjectedEvent("ev-tachypnea", "patient-06", "tachypnea", 195, 212, "warning"),
            InjectedEvent("ev-dia-htn", "patient-10", "diastolic_hypertension", 195, 212, "warning"),
        ]
    )
    return base


def active_events_by_patient(events: List[InjectedEvent]) -> Dict[str, List[InjectedEvent]]:
    grouped: Dict[str, List[InjectedEvent]] = {}
    for ev in events:
        grouped.setdefault(ev.patient_id, []).append(ev)
    return grouped
