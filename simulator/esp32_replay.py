from __future__ import annotations

import argparse
import json
import os
import random
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List

from backend.config import load_config
from edge_client.client import EdgeClient
from edge_client.local_buffer import LocalPacketBuffer
from shared.schemas import PoseContextFrame, SensorHealth, TelemetryPacket
from simulator.profiles import get_patient_profiles


def generate_esp32_packets(
    patient_id: str = "patient-01",
    count: int = 30,
    outage_start: int = 12,
    outage_end: int = 18,
    dropout_step: int = 22,
    start_seq: int = 1000,
    seed: int = 7,
) -> List[tuple[TelemetryPacket, bool]]:
    rng = random.Random(seed)
    profiles = {p.patient_id: p for p in get_patient_profiles()}
    profile = profiles.get(patient_id) or get_patient_profiles()[0]
    base_ts = datetime.now(timezone.utc) - timedelta(seconds=count * 2)
    items: List[tuple[TelemetryPacket, bool]] = []

    for i in range(count):
        is_outage = outage_start <= i <= outage_end
        is_loose = dropout_step <= i <= dropout_step + 1
        ts = base_ts + timedelta(seconds=i * 2)
        hr = profile.resting_hr + rng.gauss(0.0, 1.8)
        spo2 = profile.resting_spo2 + rng.gauss(0.0, 0.25)
        battery = round(max(12.0, 26.0 - i * 0.4), 1)
        rssi = -95 if is_outage else -62 - (i % 8)
        pkt = TelemetryPacket(
            device_id=f"esp32-band-{patient_id[-2:]}",
            patient_id=profile.patient_id,
            seq=start_seq + i,
            timestamp=ts,
            hr=round(hr, 1),
            spo2=round(min(100.0, spo2), 1),
            temp_c=round(profile.resting_temp_c + rng.gauss(0.0, 0.05), 2),
            rr=round(profile.resting_rr + rng.gauss(0.0, 0.4), 1),
            systolic_bp=round(profile.resting_sbp + rng.gauss(0.0, 2.0), 1),
            diastolic_bp=round(profile.resting_dbp + rng.gauss(0.0, 1.5), 1),
            activity_level=0.1,
            signal_quality=0.2 if is_loose else 0.96,
            buffered_offline=is_outage,
            source="esp32_band",
            battery_pct=battery,
            rssi_dbm=rssi,
            firmware_version="0.1.0-ref",
            sensor_health=SensorHealth(
                ppg_ok=not is_loose,
                temp_ok=True,
                imu_ok=True,
                bp_source="ble_cuff" if i % 10 == 0 else "simulated",
            ),
            pose_context=PoseContextFrame(activity_state="rest"),
        )
        items.append((pkt, is_outage))
    return items


def run_replay(
    api_url: str = "http://127.0.0.1:8000/api/ingest/batch",
    patient_id: str = "patient-01",
    count: int = 30,
    outage_demo: bool = True,
    delay_s: float = 0.0,
    dry_run: bool = False,
) -> dict:
    cfg = load_config()
    token = os.getenv("RPM_API_TOKEN") or str(cfg["resolved_api_token"])
    packets = generate_esp32_packets(
        patient_id=patient_id,
        count=count,
        outage_start=10 if outage_demo else 9999,
        outage_end=16 if outage_demo else -1,
    )

    with tempfile.TemporaryDirectory() as tmp:
        buf = LocalPacketBuffer(Path(tmp) / "esp32_replay.db")

        def transport(batch: List[TelemetryPacket]) -> dict:
            if dry_run:
                return {"inserted": len(batch), "duplicates": 0}
            body = json.dumps({"packets": [p.model_dump(mode="json") for p in batch]}).encode("utf-8")
            req = urllib.request.Request(
                api_url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {token}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))

        edge = EdgeClient(buf, transport_fn=transport)
        delivered = 0
        buffered = 0
        replayed = 0
        duplicates = 0

        for pkt, is_outage in packets:
            edge.set_offline(is_outage)
            res = edge.emit(pkt)
            delivered += res.delivered
            buffered += res.buffered
            replayed += res.replayed
            duplicates += res.duplicates
            if delay_s > 0:
                time.sleep(delay_s)

        edge.set_offline(False)
        final_flush = edge.flush_buffered()
        replayed += final_flush.replayed
        duplicates += final_flush.duplicates
        buf.close()

    return {
        "patient_id": patient_id,
        "generated": len(packets),
        "delivered_direct": delivered,
        "buffered_events": buffered,
        "replayed": replayed,
        "duplicates": duplicates,
        "dry_run": dry_run,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Virtual ESP32 wearable band replay client")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000/api/ingest/batch")
    parser.add_argument("--patient", default="patient-01")
    parser.add_argument("--count", type=int, default=30)
    parser.add_argument("--outage-demo", action="store_true")
    parser.add_argument("--delay", type=float, default=0.05)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    summary = run_replay(
        api_url=args.api_url,
        patient_id=args.patient,
        count=args.count,
        outage_demo=args.outage_demo,
        delay_s=args.delay,
        dry_run=args.dry_run,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
