from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field

ActivityState = Literal["rest", "walking", "exercise", "recovery", "fall"]
AlertTier = Literal["info", "warning", "critical"]
AlertStatus = Literal["active", "acknowledged", "resolved", "auto_resolved"]
TelemetrySource = Literal["simulated", "esp32_band", "live_camera_hybrid"]
BPSource = Literal["simulated", "ble_cuff", "manual_spot_check"]


class SensorHealth(BaseModel):
    """Per-sensor status emitted by wearable hardware or simulated telemetry."""

    ppg_ok: bool = True
    temp_ok: bool = True
    imu_ok: bool = True
    bp_source: BPSource = "simulated"


class PoseContextFrame(BaseModel):
    """Unified pose/activity context contract matching ReMotion pose kinematics."""

    activity_state: ActivityState = "rest"
    exercise_type: str = "none"
    rep_count: int = Field(default=0, ge=0)
    rep_quality: float = Field(default=100.0, ge=0.0, le=100.0)
    rom_deg: float = Field(default=0.0, ge=0.0, le=180.0)
    movement_speed: float = Field(default=0.0, ge=0.0)
    fall_detected: bool = False
    fall_confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class TelemetryPacket(BaseModel):
    """Schema-validated wearable + pose packet with sequencing and device metadata."""

    device_id: str = Field(min_length=2, max_length=64)
    patient_id: str = Field(min_length=2, max_length=64)
    seq: int = Field(ge=1)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    hr: float = Field(ge=20.0, le=250.0)
    spo2: float = Field(ge=50.0, le=100.0)
    temp_c: float = Field(ge=32.0, le=43.0)
    rr: float = Field(ge=4.0, le=60.0)
    systolic_bp: float = Field(ge=50.0, le=260.0)
    diastolic_bp: float = Field(ge=30.0, le=160.0)
    activity_level: float = Field(ge=0.0, le=1.0)
    signal_quality: float = Field(default=1.0, ge=0.0, le=1.0)
    buffered_offline: bool = False
    pose_context: PoseContextFrame = Field(default_factory=PoseContextFrame)
    source: TelemetrySource = "simulated"
    battery_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    rssi_dbm: Optional[int] = Field(default=None, ge=-120, le=0)
    firmware_version: Optional[str] = Field(default=None, max_length=32)
    sensor_health: SensorHealth = Field(default_factory=SensorHealth)


class PatientProfile(BaseModel):
    patient_id: str
    device_id: str
    name: str
    age: int
    condition: str
    resting_hr: float
    exercise_hr_peak: float
    resting_spo2: float
    resting_temp_c: float
    resting_rr: float
    resting_sbp: float
    resting_dbp: float
    target_rom_deg: float
    primary_exercise: str
    beta_blocker: bool = False
    is_live_demo_patient: bool = False


class DetectionExplanation(BaseModel):
    rule_key: str
    tier: AlertTier
    signal: str
    observed_value: float
    baseline_ref: str
    deviation_z: float
    activity_context: str
    title: str
    rationale: str


class ForecastResult(BaseModel):
    patient_id: str
    computed_at: datetime
    trajectory: Literal["improving", "stable", "deteriorating"]
    early_warning_score: int = Field(ge=0, le=100)
    horizon_steps: int = 12
    horizon_sim_sec: float = 24.0
    horizon_label: str = "+24s sim (12 steps)"
    mapped_horizon_note: str = (
        "Accelerated demo: 12 steps = 24s sim time (maps to ~2h only at 10-min sampling)"
    )
    projected_hr: float
    projected_spo2: float
    projected_temp: float
    projected_rom: float
    recovery_score: float
    time_to_threshold_min: Optional[float] = None
    deterioration_flag: bool = False
    notes: List[str] = Field(default_factory=list)


class AlertRecord(BaseModel):
    alert_id: str
    patient_id: str
    patient_name: str
    tier: AlertTier
    status: AlertStatus
    rule_key: str
    title: str
    explanation: str
    signal_breakdown: List[str]
    risk_score: int
    activity_context: str
    created_at: datetime
    updated_at: datetime
    occurrences: int = 1
    suppressed_duplicates: int = 0
    acknowledged_by: Optional[str] = None
    resolved_by: Optional[str] = None
    resolution_note: Optional[str] = None
    news2_score: Optional[int] = None
    is_maintenance: bool = False


class DataGapRecord(BaseModel):
    patient_id: str
    device_id: str
    start_ts: datetime
    end_ts: datetime
    duration_seconds: float
    expected_seq_start: int
    expected_seq_end: int
    recovered_packets: int = 0
    reason: str = "connectivity_gap"


class BaselineBand(BaseModel):
    regime: str
    sample_count: int
    warmed_up: bool
    stats: Dict[str, Dict[str, float]]  # metric -> {"median": ..., "mad": ..., "ewma": ..., "std": ...}
