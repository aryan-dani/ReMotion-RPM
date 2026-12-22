# ReMotion-RPM Evaluation Report (5-Seed Benchmark)

Measured offline across **5 deterministic seeds** (`[42, 101, 202, 303, 404]`, `SimulatedPoseAdapter` only, 10 patients x 240 steps = **12000** packets total).

## 1. Three-Way Ablation (Activity-Aware vs Adaptive p95 vs Naive Static)

| System Variant | Event Recall | Tick Precision | False Trigger Ticks / Seed | Post-Cooldown False Alerts / Seed |
| :--- | ---: | ---: | ---: | ---: |
| **Activity-Aware (ReMotion Context)** | 100.0% +/- 0.0% | 98.7% +/- 0.0% | 3.0 +/- 0.0 | 3.0 +/- 0.0 |
| Adaptive Activity-Blind (Global p95) | 48.0% +/- 4.0% | 34.0% +/- 1.7% | 211.0 +/- 9.0 | 27.4 +/- 1.4 |
| Naive Static (Resting Only) | 90.0% +/- 0.0% | 21.3% +/- 0.1% | 799.2 +/- 6.0 | 66.8 +/- 1.0 |

*Apples-to-apples cooldown note: Post-cooldown counts apply identical 45s per-(patient, rule) deduplication to all three variants. Hardware maintenance alerts (`sensor_detached`, `battery_low`, `device_offline_too_long`) are tracked separately below and excluded from clinical vital precision/recall.*

- Mean alert records per seed: **20.4** clinical records (**202.4** duplicate repeats suppressed) plus **2.0** device maintenance alerts.
- Standalone `IsolationForest` (`info` tier, enabled=True): **0.0** standalone outlier ticks/seed outside primary clinical rules.

## 2. Per-Scenario Detection Metrics (Aggregated Over 5 Seeds)

| Scenario | Events Detected | Tick Precision | Tick Recall | Tick F1 | Mean Latency (s) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `resting_tachycardia` | 5/5 | 100.0% +/- 0.0% | 95.2% +/- 0.0% | 97.6% +/- 0.0% | 2.0s |
| `resting_bradycardia` | 5/5 | 100.0% +/- 0.0% | 94.4% +/- 0.0% | 97.1% +/- 0.0% | 2.0s |
| `tachypnea` | 5/5 | 100.0% +/- 0.0% | 77.8% +/- 0.0% | 87.5% +/- 0.0% | 8.0s |
| `diastolic_hypertension` | 5/5 | 100.0% +/- 0.0% | 88.9% +/- 0.0% | 94.1% +/- 0.0% | 4.0s |
| `spo2_desaturation` | 5/5 | 100.0% +/- 0.0% | 94.7% +/- 0.0% | 97.3% +/- 0.0% | 2.0s |
| `abnormal_hr_recovery` | 5/5 | 100.0% +/- 0.0% | 73.3% +/- 0.0% | 84.6% +/- 0.0% | 8.0s |
| `rom_decline` | 5/5 | 100.0% +/- 0.0% | 95.8% +/- 0.0% | 97.9% +/- 0.0% | 2.0s |
| `slow_multiday_deterioration` | 5/5 | 95.6% +/- 0.1% | 56.2% +/- 0.7% | 70.8% +/- 0.5% | 79.6s |
| `fever_onset` | 5/5 | 100.0% +/- 0.0% | 88.9% +/- 0.0% | 94.1% +/- 0.0% | 8.0s |
| `fall_event` | 5/5 | 100.0% +/- 0.0% | 100.0% +/- 0.0% | 100.0% +/- 0.0% | 0.0s |

## 3. Slow Deterioration Early-Warning Lead Time (Dual Baseline)

- Target scenario: `slow_multiday_deterioration (patient-05)` starting at step 120
- Activity-aware CUSUM / Holt trend alert: **Step 159.8**
- Naive any-state static breach (`SpO2<=91.5%`, `Temp>=37.9 C`, or `HR>=rest+28`): **Step 150.2** (lead: **-9.6 steps**)
- Resting-only static SpO2/Temp breach (`SpO2<=91.5%` or `Temp>=37.9 C` at rest): **Step 210.4** (lead: **50.6 steps**)

## 4. Connectivity, Recovery & Idempotency Audit (All 5 Seeds)

- Generated packets: **12000** | Stored in SQLite WAL: **12000**
- Data loss: **0** packets
- Buffered offline packets synced on reconnect: **210**
- Intentional duplicate replay rejections: **20** (0 duplicate rows)
- Sequence order violations: **0**
- `device_offline_too_long` alerts raised (>30s demo timeout): **5**
- False clinical anomaly alarms caused purely by connectivity gaps: **0**

## 5. Ingestion Throughput & End-to-End Latency

- Synchronous SQLite WAL pipeline throughput: **243.8 packets/s**
- Latency: mean **4.1 ms**, p50 **2.7 ms**, p95 **8.15 ms**, p99 **54.56 ms**

## 6. Known Weaknesses and Honest Limitations

- Tick-level recall on ramping or short events stays below 100% by design because persistence confirmation (`persistence_warn_ticks: 2`) and the 4-tick HR recovery observation window trade 2 to 8 seconds of latency to reject single-tick jitter.
- Adaptive Global p95 shows the core trade-off of activity-blind adaptation: raising the ceiling to absorb exercise suppresses some false alarms but risks missing true resting tachycardia.
- All telemetry is synthetic (`SimulatedPoseAdapter`), thresholds in `config/thresholds.yaml` are illustrative defaults (not clinically validated), and `device_offline_timeout_s: 30` is accelerated for the demo (recommended home setting: 15 min).

## 7. Generated Charts

- [Three-Way Ablation Comparison](charts/ablation_false_alerts.png)
- [Per-Scenario Detection Metrics](charts/per_event_metrics.png)
- [Slow Deterioration Early Warning](charts/early_warning_deterioration.png)
