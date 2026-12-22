# How ReMotion-RPM Works: Slide-Ready Technical Summary

## Slide 1: Problem & Two-Layer Architecture

Conventional remote monitoring cries wolf during everyday movement (a heart rate of 128 bpm is normal during rehab exercises and alarming at rest). ReMotion-RPM combines:

1. **Primary Sensing Layer (Wearable Band + Store-and-Forward)**: Current prototype runs on a deterministic simulator with an ESP32-S3-ready JSON contract (`MAX30102` HR/SpO2/PPG-RR estimate, `MAX30205` skin temp, `MPU6050` IMU, LittleFS FIFO buffer, optional BLE BP cuff `0x1810` for spot checks). Marked honestly as **reference firmware, not yet fabricated**.
2. **Differentiator Layer (ReMotion Activity Context)**: Unified `PoseContextFrame` (`activity_state`, `exercise_type`, `rep_count`, `rep_quality`, `rom_deg`, `movement_speed`, `fall_detected`, `fall_confidence`) via an interchangeable `PoseSourceAdapter` (simulated for deterministic eval; optional local browser MediaPipe camera mode).

## Slide 2: Personal Baselines & Beta-Blocker Nuance

Each patient calibrates three separate baselines (`rest`, `walking`, `exercise`):
- **Median + MAD Warm-up (18 clean samples)**: Adapts to personal physiology (for example, COPD resting SpO2 at 93.4%, beta-blocked resting HR at 55 bpm).
- **Guarded Slow EWMA (`alpha = 0.025`)**: Clamped within `+-1.2 sigma` of the anchor median so slow multi-day illness cannot pull the baseline away.
- **Beta-Blocker Adjustment**: Lowers exertional HR cap delta (`+10` vs `+18` bpm), HRR drop expectation (`>= 8` vs `>= 12` bpm), and resting bradycardia floor (`42` vs `48` bpm) for patients flagged `beta_blocker=True`.

## Slide 3: Explainable Detectors & Maintenance Separation

Every alert includes `signal`, `observed vs baseline`, `z-score`, `activity_context`, and plain rationale:
- **Clinical rules**: Resting tachycardia & bradycardia, exertional ceiling, abnormal post-exercise HRR, SpO2 desaturation, fever onset, standalone resting RR (tachypnea/bradypnea), systolic + diastolic BP, ReMotion ROM decline, fall detection, and steady-rest directional CUSUM (`>= 2` axes).
- **Secondary ML**: Per-patient `IsolationForest` (`info` tier, persisted `>= 3` ticks).
- **Device maintenance (never escalated to critical clinical alerts)**: `sensor_detached` (6 poor-signal ticks), `battery_low` (`<= 20%`), `device_offline_too_long` (`> 30s` demo / `15 min` home).
- **NEWS2-ref chip**: Illustrative wearable-only reference score omitting AVPU and supplemental O2.

## Slide 4: Trend Forecasting, Alert Triage & Dual Views

- **Horizon-Honest Damped Holt Smoothing (`phi = 0.85`)**: Filters strictly to steady resting vitals (plus separate active ROM series), prevents post-exercise overshoot, displays exact simulation horizon (`+24s sim, 12 steps` with explicit time-scale mapping note), Early Warning Score (`0-100`), recovery score, and time-to-threshold.
- **Multi-Signal Escalation & Cooldowns**: Concurrent clinical signals (`fall + low SpO2`) escalate to a single `critical` card; 20s/45s/90s cooldowns suppress duplicates; clean streaks auto-resolve.
- **Dual UI Roles**: **Clinician View** (bands, z-scores, CUSUM, ROM chart, export CSV/JSON, resolution notes) and **Caregiver View** (plain-language reassurance, band reminders, simple acknowledgement).

## Slide 5: Intermittent Connectivity & Measured Results

- **Edge Outbox (`EdgeClient` + `LocalPacketBuffer` / ESP32 LittleFS)**: Queues offline packets in FIFO order and replays idempotently via `PRIMARY KEY (patient_id, device_id, seq)` with `INSERT OR IGNORE`.
- **5-Seed Three-Way Ablation (12,000 packets, identical 45s cooldowns)**:
  - **Activity-Aware**: `100.0%` recall, **`98.7%` tick precision**, **`3.0`** post-cooldown false alerts/seed
  - **Adaptive Blind (Global p95)**: `48.0%` recall, `34.0%` precision, `27.4` post-cooldown false alerts/seed
  - **Naive Static (Resting Only)**: `90.0%` recall, `21.3%` precision, `66.8` post-cooldown false alerts/seed
  - **Connectivity**: `0` lost packets, `210` replayed, `20` duplicate replays rejected, `0` gap false alarms.

## Slide 6: Hardware Honesty & Clinical Role

- Clearly separate **Implemented & Measured** software vs **Planned ESP32-S3 Reference Band**.
- State limitations clearly: synthetic vitals, wrist PPG cannot replace a BP cuff, MAX30205 reads skin temp (needs offset calibration), illustrative thresholds, single-site prototype.
- Explicit framing: **supports qualified clinicians and caregivers; never diagnoses or replaces them.**
