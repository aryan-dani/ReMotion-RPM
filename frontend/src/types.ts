export type ActivityState = "rest" | "walking" | "exercise" | "recovery" | "fall";
export type AlertTier = "info" | "warning" | "critical";
export type AlertStatus = "active" | "acknowledged" | "resolved" | "auto_resolved";
export type TelemetrySource = "simulated" | "esp32_band" | "live_camera_hybrid";
export type BPSource = "simulated" | "ble_cuff" | "manual_spot_check";
export type ViewMode = "clinician" | "caregiver";

export interface SensorHealth {
  ppg_ok: boolean;
  temp_ok: boolean;
  imu_ok: boolean;
  bp_source: BPSource;
}

export interface DeviceStatus {
  source: TelemetrySource;
  battery_pct: number | null;
  rssi_dbm: number | null;
  firmware_version: string | null;
  sensor_health: SensorHealth | null;
  offline: boolean;
  buffered_packets: number;
  demo_timeout_s: number;
  recommended_home_timeout_s: number;
}

export interface PoseContextFrame {
  activity_state: ActivityState;
  exercise_type: string;
  rep_count: number;
  rep_quality: number;
  rom_deg: number;
  movement_speed: number;
  fall_detected: boolean;
  fall_confidence: number;
}

export interface TelemetryPacket {
  device_id: string;
  patient_id: string;
  seq: number;
  timestamp: string;
  hr: number;
  spo2: number;
  temp_c: number;
  rr: number;
  systolic_bp: number;
  diastolic_bp: number;
  activity_level: number;
  signal_quality: number;
  buffered_offline: boolean;
  pose_context: PoseContextFrame;
  source: TelemetrySource;
  battery_pct: number | null;
  rssi_dbm: number | null;
  firmware_version: string | null;
  sensor_health: SensorHealth;
}

export interface PatientProfile {
  patient_id: string;
  device_id: string;
  name: string;
  age: number;
  condition: string;
  resting_hr: number;
  exercise_hr_peak: number;
  resting_spo2: number;
  resting_temp_c: number;
  resting_rr: number;
  resting_sbp: number;
  resting_dbp: number;
  target_rom_deg: number;
  primary_exercise: string;
  beta_blocker: boolean;
  is_live_demo_patient: boolean;
}

export interface BaselineMetricStats {
  median: number;
  mad: number;
  ewma: number;
  std: number;
}

export interface BaselineBand {
  regime: string;
  sample_count: number;
  warmed_up: boolean;
  stats: Record<string, BaselineMetricStats>;
}

export interface ForecastResult {
  patient_id: string;
  computed_at: string;
  trajectory: "improving" | "stable" | "deteriorating";
  early_warning_score: number;
  horizon_steps: number;
  horizon_sim_sec: number;
  horizon_label: string;
  mapped_horizon_note: string;
  projected_hr: number;
  projected_spo2: number;
  projected_temp: number;
  projected_rom: number;
  recovery_score: number;
  time_to_threshold_min: number | null;
  deterioration_flag: boolean;
  notes: string[];
}

export interface AlertRecord {
  alert_id: string;
  patient_id: string;
  patient_name: string;
  tier: AlertTier;
  status: AlertStatus;
  rule_key: string;
  title: string;
  explanation: string;
  signal_breakdown: string[];
  risk_score: number;
  activity_context: string;
  created_at: string;
  updated_at: string;
  occurrences: number;
  suppressed_duplicates: number;
  acknowledged_by: string | null;
  resolved_by: string | null;
  resolution_note: string | null;
  news2_score: number | null;
  is_maintenance: boolean;
}

export interface DataGapRecord {
  patient_id: string;
  device_id: string;
  start_ts: string;
  end_ts: string;
  duration_seconds: number;
  expected_seq_start: number;
  expected_seq_end: number;
  recovered_packets: number;
  reason: string;
}

export interface DemoStats {
  running: boolean;
  step: number;
  total_steps: number;
  speed: number;
  sim_time: string | null;
  offline_patients: string[];
  context_blind_false_alerts: number;
  activity_aware_suppressed: number;
  live_pose_mode: "simulated" | "camera";
}

export interface PatientSummary {
  profile: PatientProfile;
  latest_packet: TelemetryPacket | null;
  risk_score: number;
  news2_reference_score: number | null;
  active_alert_count: number;
  highest_tier: AlertTier | null;
  offline: boolean;
  buffered_packets: number;
  device_status: DeviceStatus;
  forecast: ForecastResult | null;
  baselines: Record<string, BaselineBand>;
}

export interface PatientDetailResponse {
  profile: PatientProfile;
  telemetry: TelemetryPacket[];
  baselines: Record<string, BaselineBand>;
  alerts: AlertRecord[];
  gaps: DataGapRecord[];
  forecast: ForecastResult | null;
  news2_reference_score: number | null;
  device_status: DeviceStatus;
}
