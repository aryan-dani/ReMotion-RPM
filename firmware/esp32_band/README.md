# ReMotion-RPM ESP32-S3 Reference Wearable Band

> **Status: Reference Firmware Only (Not Yet Fabricated or Hardware-Tested).**  
> This folder documents the planned low-cost wearable band tier and matches the exact `TelemetryPacket` JSON contract ingested by `POST /api/ingest/batch`. No physical PCB bring-up is claimed in the current prototype.

## Architecture & Wiring (ESP32-S3 DevKitC-1)

```mermaid
flowchart LR
    PPG["MAX30102\n(HR, SpO2, PPG-RR est.)"] -- "I2C (0x57)\nSDA=GPIO8 SCL=GPIO9" --> MCU["ESP32-S3 DevKitC-1\nLittleFS FIFO Queue\n+ NVS seq counter"]
    TEMP["MAX30205\n(Skin Temp)"] -- "I2C (0x48)" --> MCU
    IMU["MPU6050\n(6-axis IMU)"] -- "I2C (0x68)" --> MCU
    BAT["3.7V LiPo + TP4056\n2:1 Divider"] -- "ADC GPIO4" --> MCU
    CUFF["Optional BLE BP Cuff\n(Service 0x1810)"] -. "BLE Spot Check" .-> MCU
    MCU -- "Wi-Fi POST /api/ingest/batch\nBearer RPM_API_TOKEN" --> API["FastAPI Backend"]
```

## Illustrative Prototype BOM

| Part | Role | Approx. Cost (INR) | Approx. Cost (USD) |
| :--- | :--- | ---: | ---: |
| ESP32-S3 DevKitC-1 | MCU + Wi-Fi/BLE + LittleFS buffer | 650 | $8 |
| MAX30102 Breakout | Optical PPG (HR, SpO2, PPG-RR estimate) | 250 | $3 |
| MAX30205 Module | Contact skin temperature | 450 | $5.5 |
| MPU6050 Breakout | 6-axis IMU (activity, jerk gating, fall) | 150 | $2 |
| 3.7V 500mAh LiPo + TP4056 | Power & USB-C charging | 350 | $4 |
| Strap / 3D-printed enclosure | Wearable shell | 300 | $3.5 |
| **Total (band only, excl. BLE BP cuff)** | | **~2,150 INR** | **~$26** |

## Honest Sensor Limitations (Important for Clinical Review)

- **Blood Pressure**: A bare wrist MAX30102 cannot accurately measure continuous cuff-grade BP. Use a paired BLE oscillometric cuff (`0x1810`) for periodic spot checks (`bp_source: "ble_cuff"`) or mark BP as `"simulated"` / `"manual_spot_check"`.
- **Respiratory Rate**: PPG-derived RR estimates suffer during arm motion. Always gate RR alerts with IMU motion (`signal_quality < 0.65` ignored by backend).
- **Skin vs Core Temperature**: MAX30205 measures contact skin temperature, which reads lower than core oral/tympanic temperature and fluctuates with ambient conditions; `SKIN_TO_CORE_OFFSET_C` is illustrative only and requires calibration.
- **No Medical Clearance**: Not FDA/CE cleared or IEC 60601 isolated; battery/charger safety and biocompatibility must be engineered before any human wear study.

## Software Verification Without Hardware

Use the virtual replay tool to send identically shaped `source="esp32_band"` telemetry (with battery drain, RSSI drops, strap-contact dropout, and Wi-Fi outage flushing) to your running backend:

```bash
python -m simulator.esp32_replay --patient patient-01 --outage-demo
```
