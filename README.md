# ReMotion-RPM: Activity-Aware Remote Patient Monitoring & Early Warning

ReMotion-RPM is an end-to-end hackathon prototype for **HC-03 (Remote Patient Monitoring & Early Warning System)**. It ingests wearable vital-sign telemetry alongside physical activity and rehabilitation pose context adapted from ReMotion, learns per-patient activity-conditioned baselines (including beta-blocker adjustments), detects meaningful deviations with explicit clinical explanations, forecasts short-horizon deterioration, handles intermittent connectivity via store-and-forward buffering, and provides dual **Clinician** and **Caregiver** dashboard views.

> **Decision Support Notice**: This system provides decision support for qualified healthcare professionals and caregivers and never replaces clinical judgment. It is a non-clinical prototype using synthetic physiology data and is not a diagnosis tool or medical device.

---

## Two-Layer Sensing & System Architecture

```mermaid
flowchart LR
    subgraph Hardware["Planned / Reference Hardware Tier"]
        ESP["ESP32-S3 Wearable Band\n(MAX30102 + MAX30205 + MPU6050\n+ LittleFS Offline Buffer)"]
        CUFF["Optional BLE BP Cuff\n(Service 0x1810 Spot Check)"]
    end
    subgraph Verified["Implemented & Verified Software Tier"]
        SIM["10-Patient Cohort Simulator\n(5-Seed Benchmark)"]
        REPLAY["Virtual ESP32 Replay\n(simulator/esp32_replay.py)"]
        EDGE["Edge Client\n(SQLite FIFO Store-and-Forward)"]
        SIMPOSE["SimulatedPoseAdapter\n(Default / Eval / Tests)"]
        CAM["Browser MediaPipe WASM\n(Optional Live Demo)"]
    end
    CUFF -. "bp_source: ble_cuff" .-> ESP
    ESP -. "Same JSON Contract" .-> API["FastAPI Ingestion & Control API\n(Bearer Auth + CORS Allowlist)"]
    SIM --> EDGE
    REPLAY --> EDGE
    EDGE --> API
    SIMPOSE --> SIM
    CAM -. "Numeric PoseContextFrame" .-> API
    API --> DB[("SQLite WAL Storage\n(auto-migrating schema)")]
    DB --> ENG["Beta-Blocker Baselines, Detectors\n(HR/SpO2/Temp/RR/BP/ROM/Fall/Device),\nHorizon-Honest Holt Forecaster,\nAlert Engine + Resolution Notes"]
    ENG --> UI["React + TypeScript + Recharts\n(Clinician View | Caregiver View)"]
```

- **Verified Software Prototype**: All tests, benchmark metrics, and screenshots run deterministically via `SimulatedPoseAdapter` and synthetic vitals.
- **Reference Hardware Tier (`firmware/esp32_band/`)**: Provides an Arduino ESP32-S3 reference sketch, wiring/BOM notes, and `python -m simulator.esp32_replay` matching the exact `TelemetryPacket` schema (`source`, `battery_pct`, `rssi_dbm`, `firmware_version`, `sensor_health`). **Physical PCB bring-up has not been performed yet.**

---

## Implemented Capabilities (Aligned to HC-03)

1. **Real-Time & Schema-Validated Streaming Ingestion**: WebSocket (`/ws/ingest`, `/ws/dashboard`) and REST (`/api/ingest/packet`, `/api/ingest/batch`, `/api/patients/{id}/export?format=csv|json`) with Pydantic v2 validation, bearer token auth (`RPM_API_TOKEN`), env-configured CORS allowlist (`RPM_CORS_ORIGINS`), device IDs, hardware metadata, monotonic sequence numbers, and structured JSON logging.
2. **Activity-Conditioned Personal Baseline Modeling (`backend/baseline_engine.py`)**: Learns separate `rest`, `walking`, and `exercise` baselines per patient using an `18`-sample Median + MAD warm-up followed by quality-filtered EWMA adaptation (`alpha = 0.025`) with a `1.2 sigma` anchor clamp so slow deterioration is never absorbed.
3. **Explainable Anomaly Detection (`backend/detectors.py`)**:
   - Activity-conditioned resting tachycardia, **beta-blocker-adjusted** exertional ceilings, HRR drops, and resting bradycardia floors (`patient-08`).
   - SpO2 desaturation, fever onset, **standalone resting respiratory rate** (tachypnea/bradypnea), **systolic + diastolic BP** checks, ReMotion ROM decline, fall detection, steady-rest directional CUSUM, and standalone `IsolationForest` (`info` tier, persisted `>= 3` ticks).
   - Separate non-clinical **device maintenance alerts** (`sensor_detached` after 6 poor-signal ticks, `battery_low` at `<= 20%`, `device_offline_too_long`) that never escalate into critical medical emergencies.
   - Illustrative `NEWS2-ref` aggregate score omitting AVPU consciousness and supplemental O2 (which wearables cannot observe).
4. **Horizon-Honest Trend Forecasting (`backend/forecaster.py`)**: Activity-filtered **damped Holt linear smoothing** (`phi = 0.85`) reports exact simulation horizon (`+24s sim, 12 steps` alongside explicit time-scale mapping note), physiologically bounded projected HR/SpO2/Temp/ROM, Early Warning Score (`0-100`), recovery score, and estimated time-to-threshold.
5. **Alert Prioritization & Triage (`backend/alert_engine.py`)**: Multi-signal clinical escalation (`fall_detected + spo2_desaturation` -> `critical`), cooldown deduplication, clean-streak auto-resolution, `device_offline_too_long` watchdogs, clinician `Acknowledge` / `Resolve` **with optional resolution notes**, and shift-summary CSV/JSON exports.
6. **Dual Clinician & Caregiver Dashboard (`frontend/src/`)**:
   - **Clinician View**: Ranked Risk Roster (with `Beta-Blocker`, `ESP32`/`CAM`, battery, and `NEWS2-ref` badges), activity-shaded HR baseline band chart, SpO2 & Temp chart, **dedicated ReMotion ROM & Rep Quality chart**, **Wearable Band Status card**, Holt forecast panel, Connectivity & Data Gap Log, and filterable Alert Queue with resolution notes.
   - **Caregiver View**: Plain-language health status, activity reassurance (*"exercising, higher HR is normal"*), band battery/strap/Wi-Fi reminders, and simple "I have seen this" acknowledgement.
7. **Intermittent Connectivity & Store-and-Forward (`edge_client/`, `backend/storage.py`)**: Persistent SQLite FIFO queue (`LocalPacketBuffer`), ordered replay on reconnect, `INSERT OR IGNORE` idempotent deduplication, late/out-of-order reconciliation, visible replay shading, and `0` gap-induced false clinical alarms.
8. **Optional Browser MediaPipe Live Camera Mode (`frontend/src/components/LiveCameraPanel.tsx`)**: Runs `@mediapipe/tasks-vision` locally in WebAssembly for demo patient `Meera Nair (patient-01)` (video stays strictly in browser memory; simulated vitals react to camera pose; auto-reverts to `SimulatedPoseAdapter` if webcam unavailable).

---

## Setup and Running

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux/macOS:
# source .venv/bin/activate

pip install -r requirements.txt
cd frontend && npm install && cd ..
```

### One-Command Launch

```bash
python run.py
```

Starts FastAPI (`http://127.0.0.1:8000`) and Vite (`http://127.0.0.1:5173`, auto-selecting the next free port if busy).

### Optional Virtual ESP32 Band Replay

With the backend running, stream hardware-shaped `source="esp32_band"` telemetry (battery drain, RSSI drops, loose-strap PPG dropout, Wi-Fi outage + flush):

```bash
python -m simulator.esp32_replay --patient patient-01 --outage-demo
```

### Tests, 5-Seed Evaluation, and Frontend Build

```bash
pytest -v
python -m evaluation.harness
cd frontend && npm run build
```

> **Note on Docker and Makefile**: [Makefile](Makefile) and [docker-compose.yml](docker-compose.yml) are included as best-effort extras; Docker Desktop was offline in this local Windows environment, so containerized execution was not tested locally. `python run.py` + SQLite WAL is the verified launcher.

---

## Benchmark Summary (5-Seed Three-Way Ablation)

From running `python -m evaluation.harness` (`seeds=[42, 101, 202, 303, 404]`, `SimulatedPoseAdapter` only, 10 patients x 240 steps x 5 seeds = **12,000 packets**; full details in [reports/evaluation_report.md](reports/evaluation_report.md)):

| System Variant | Event Recall | Tick Precision | False Trigger Ticks / Seed | Post-Cooldown False Alerts / Seed |
| :--- | ---: | ---: | ---: | ---: |
| **Activity-Aware (ReMotion Context)** | **100.0% +/- 0.0%** | **98.7% +/- 0.0%** | **3.0 +/- 0.0** | **3.0 +/- 0.0** |
| Adaptive Activity-Blind (Global p95) | 48.0% +/- 4.0% | 34.0% +/- 1.7% | 211.0 +/- 9.0 | 27.4 +/- 1.4 |
| Naive Static (Resting Only) | 90.0% +/- 0.0% | 21.3% +/- 0.1% | 799.2 +/- 6.0 | 66.8 +/- 1.0 |

- **10/10 Clinical Scenarios (50/50 events across 5 seeds)**: Includes `resting_tachycardia`, `resting_bradycardia`, `tachypnea`, `diastolic_hypertension`, `spo2_desaturation`, `abnormal_hr_recovery`, `rom_decline`, `slow_multiday_deterioration`, `fever_onset`, and `fall_event`.
- **Alert Fatigue Suppression**: Mean `20.4` clinical alert records/seed (`202.4` duplicate repeats suppressed) plus `2.0` device maintenance alerts/seed kept separate from clinical escalation.
- **Standalone `IsolationForest` (`info` tier)**: `0.0` standalone outlier ticks/seed outside primary clinical rules.
- **Dual Early-Warning Lead Time (`patient-05`)**: With damped Holt (`phi = 0.85`), the early CUSUM/Holt alert triggers at **Step 159.8** vs **Step 150.2** for naive any-state breach (**-9.6 steps** lead, as naive any-state triggers early on mid-exercise HR) and **Step 210.4** for resting-only SpO2/Temp breach (**50.6 steps** lead).
- **Connectivity & Idempotency (5 seeds)**: `12,000 / 12,000` packets preserved (**0 data loss**), `210` buffered packets replayed in order, `20` duplicate replays rejected, `0` order violations, `5` offline watchdogs fired, and **0** gap-induced false alarms.
- **Synchronous SQLite WAL Throughput**: **243.8 packets/s** (mean `4.1 ms`, p50 `2.7 ms`, p95 `8.15 ms`, p99 `54.56 ms`).

---

## Dashboard Screenshots (Deterministic Simulated Adapter)

| Clinician Overview: Roster, Escalated Alerts & Band Status | Slow Deterioration Forecast & Personal Band |
| :---: | :---: |
| ![Overview](docs/screenshots/01_overview_roster_and_alerts.png) | ![Forecast](docs/screenshots/02_activity_band_and_forecast.png) |

| Edge Offline Buffering | Store-and-Forward Replay | Alert Triage & Resolution Notes | Caregiver Companion View |
| :---: | :---: | :---: | :---: |
| ![Offline](docs/screenshots/03a_offline_buffering.png) | ![Recovered](docs/screenshots/03b_outage_recovered_sync.png) | ![Triage](docs/screenshots/04_clinician_ack_and_triage.png) | ![Caregiver](docs/screenshots/05_caregiver_view.png) |

---

## Explicit Assumptions, Limitations, and Clinical Role

- **Simulated Telemetry & Reference Hardware**: All vitals (including reactive vitals in Live Camera mode) are synthesized. The [ESP32-S3 reference firmware](firmware/esp32_band/README.md) is not fabricated or hardware-tested yet.
- **Wearable Sensor Physics**: Bare wrist MAX30102 cannot supply reliable continuous blood pressure (use a paired BLE oscillometric cuff `0x1810` for spot checks); PPG-derived RR is motion-sensitive; MAX30205 measures skin temperature rather than core temperature and requires calibration.
- **Illustrative Thresholds & Demo Timing**: Parameters in [config/thresholds.yaml](config/thresholds.yaml) are illustrative engineering defaults, not clinically validated limits. `device_offline_timeout_s: 30` is accelerated for demos (recommended home setting: `15 min`). `NEWS2-ref` omits AVPU consciousness and supplemental O2.
- **Single-Site Research Prototype**: Uses local SQLite WAL storage and a dev bearer token without EHR/FHIR integration, HIPAA certification, or regulatory clearance. Supports qualified healthcare professionals and caregivers; never diagnoses or replaces clinical care.

## Further Reading

- [5-Seed Evaluation Report](reports/evaluation_report.md)
- [ESP32-S3 Reference Band BOM & Wiring](firmware/esp32_band/README.md)
- [How It Works (Slide-Ready Summary)](docs/how_it_works.md)
- [Live Demo Script](docs/demo_script.md)
