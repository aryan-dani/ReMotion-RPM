# ReMotion-RPM Live Demo Script (4 to 5 Minutes)

## Pre-Flight

1. Run `python run.py` and open the printed dashboard URL (`http://127.0.0.1:5173`).
2. Highlight the top dark banner: **Decision support only, not a diagnosis.**

## Act 1: Activity-Aware Baselines vs Context-Blind False Alarms (60s)

1. Choose `4x Speed` and click **Start Accelerated Demo**.
2. Keep **Meera Nair (patient-01)** selected. As walking and exercise start (`step 50-75`), show the teal baseline band stepping up smoothly while the **ReMotion Exercise ROM & Rep Quality** chart tracks active ROM vs target.
3. Point to `False Alarms Avoided vs Context-Blind` climbing cleanly with zero false exercise alarms.
4. Click **Lakshmi Iyer (patient-08)** to highlight the **Beta-Blocker Adjusted** badge and lower resting baseline (`55 bpm`).

## Act 2: Multi-Signal Alerts, Honest Forecasting & Triage Notes (60s)

1. Click **Suresh Menon (patient-05)** past step `140`: show `DETERIORATING` Holt trend forecast (`+24s sim (12 steps)` with explicit time-scale note), CUSUM multi-vital drift, and `NEWS2-ref` chip.
2. Inspect **Harish Patil (patient-09)** critical multi-signal escalation (`fall_detected + spo2_desaturation`).
3. Type a short resolution note (for example, `"Verified seated rest; notified physician"`) and click **Ack** then **Resolve**.
4. Click **Export CSV** in the patient header to download a clean shift summary including hardware metadata.

## Act 3: ESP32 Wearable Band Tier, Outage Recovery & Caregiver View (60s)

1. Inspect the **Wearable Band Status** card (`battery %`, `RSSI`, `PPG/TEMP/IMU` health flags, `BP Source`, demo vs home timeout note).
2. Optional terminal beat: run `python -m simulator.esp32_replay --patient patient-01 --outage-demo` to stream `source="esp32_band"` packets with battery drain, loose-strap PPG dropout (`sensor_detached` maintenance alert, never escalated to critical!), and Wi-Fi outage flush.
3. Click **Simulate Outage (Meera)** -> watch `N queued` -> click **Reconnect Meera (Flush)** -> verify amber **Buffered Outage Replay** shading and zero lost readings.
4. Switch the top toggle from **Clinician** to **Caregiver** to show the plain-language companion view (`All Good / Worth Checking / Call Clinic`, activity reassurance, and battery/strap reminders).

## Act 4: Optional Live Camera Demo (60s)

1. Toggle **Live Camera Demo** -> **Live Webcam MediaPipe** (local WASM only; auto-reverts to Simulated if camera unavailable).
2. Raise one arm (`Standing / Seated Sky Reach`) -> HR responds with lag while false alarms avoided increments.
3. Sit still and click **Inject Resting Tachycardia** (or **Simulate Fall**) to trigger an immediate resting alert.
