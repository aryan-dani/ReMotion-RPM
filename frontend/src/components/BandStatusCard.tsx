import React from "react";
import { Battery, Cpu, Signal, WifiOff } from "lucide-react";
import type { DeviceStatus } from "../types";

interface BandStatusCardProps {
  deviceId: string;
  status: DeviceStatus;
}

function sourceLabel(src: DeviceStatus["source"]): string {
  if (src === "esp32_band") return "ESP32 Band (ref)";
  if (src === "live_camera_hybrid") return "Webcam Pose + Sim Vitals";
  return "Simulated Wearable";
}

export const BandStatusCard: React.FC<BandStatusCardProps> = ({ deviceId, status }) => {
  const batt = status.battery_pct;
  const battColor =
    batt === null ? "#64748b" : batt <= 15 ? "#dc2626" : batt <= 30 ? "#d97706" : "#059669";
  const sh = status.sensor_health;

  return (
    <section className="panel">
      <div className="panel-header">
        <h2 style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          <Cpu size={13} />
          Wearable Band Status ({deviceId})
        </h2>
        <span
          className={`badge ${
            status.source === "esp32_band" ? "badge-info" : "badge-muted"
          }`}
        >
          {sourceLabel(status.source)}
        </span>
      </div>

      <div className="forecast-box num" style={{ gap: 8 }}>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 12, fontSize: 12 }}>
          <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
            <Battery size={14} color={battColor} />
            Battery:{" "}
            <strong style={{ color: battColor }}>
              {batt !== null ? `${batt.toFixed(0)}%` : "N/A"}
            </strong>
          </span>

          <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
            {status.offline ? <WifiOff size={13} color="#d97706" /> : <Signal size={13} color="#0f766e" />}
            RSSI:{" "}
            <strong>
              {status.rssi_dbm !== null ? `${status.rssi_dbm} dBm` : "N/A"}
            </strong>
          </span>

          {status.firmware_version && (
            <span>
              FW: <strong>{status.firmware_version}</strong>
            </span>
          )}
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
          <span className={`badge ${sh?.ppg_ok ? "badge-ok" : "badge-warning"}`}>
            PPG {sh?.ppg_ok ? "OK" : "CHECK STRAP"}
          </span>
          <span className={`badge ${sh?.temp_ok ? "badge-ok" : "badge-warning"}`}>
            TEMP {sh?.temp_ok ? "OK" : "FAULT"}
          </span>
          <span className={`badge ${sh?.imu_ok ? "badge-ok" : "badge-warning"}`}>
            IMU {sh?.imu_ok ? "OK" : "FAULT"}
          </span>
          <span className="badge badge-muted">
            BP Source: {sh?.bp_source || "simulated"}
          </span>
        </div>

        <div style={{ fontSize: 11, color: "#64748b", lineHeight: 1.4 }}>
          Demo offline timeout: <strong>{status.demo_timeout_s}s</strong> (recommended home setting:{" "}
          <strong>{Math.round(status.recommended_home_timeout_s / 60)} min</strong>). Planned ESP32-S3
          band specs: MAX30102 + MAX30205 + MPU6050 (reference firmware; BLE cuff for spot BP).
        </div>
      </div>
    </section>
  );
};
