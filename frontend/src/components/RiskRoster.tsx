import React from "react";
import { WifiOff } from "lucide-react";
import type { PatientSummary } from "../types";

interface RiskRosterProps {
  patients: PatientSummary[];
  selectedPatientId: string;
  onSelectPatient: (patientId: string) => void;
}

function tierBadgeClass(tier: PatientSummary["highest_tier"]): string {
  if (tier === "critical") return "badge badge-critical";
  if (tier === "warning") return "badge badge-warning";
  if (tier === "info") return "badge badge-info";
  return "badge badge-ok";
}

function activityBadge(state: string): string {
  if (state === "exercise") return "badge badge-ok";
  if (state === "walking") return "badge badge-info";
  if (state === "fall") return "badge badge-critical";
  if (state === "recovery") return "badge badge-warning";
  return "badge badge-muted";
}

export const RiskRoster: React.FC<RiskRosterProps> = ({
  patients,
  selectedPatientId,
  onSelectPatient,
}) => {
  return (
    <aside className="panel">
      <div className="panel-header">
        <h2>Ranked Risk Roster</h2>
        <span className="badge badge-muted num">{patients.length} monitored</span>
      </div>

      <div className="roster-list">
        {patients.map((item) => {
          const { profile, latest_packet: pkt } = item;
          const isSelected = profile.patient_id === selectedPatientId;
          const activity = pkt?.pose_context.activity_state || "rest";

          return (
            <button
              key={profile.patient_id}
              type="button"
              className={`roster-item ${isSelected ? "selected" : ""}`}
              onClick={() => onSelectPatient(profile.patient_id)}
            >
              <div className="roster-top">
                <span className="roster-name">
                  {profile.name}
                  {profile.is_live_demo_patient ? " (Demo)" : ""}
                </span>
                <span className={`${tierBadgeClass(item.highest_tier)} num`}>
                  Risk {item.risk_score}
                </span>
              </div>

              <div className="roster-sub">
                {profile.age}y, {profile.condition}
              </div>

              <div style={{ display: "flex", alignItems: "center", gap: 4, flexWrap: "wrap" }}>
                {profile.beta_blocker && (
                  <span className="badge badge-info" style={{ fontSize: 10, padding: "1px 5px" }}>
                    Beta-Blocker
                  </span>
                )}
                {item.device_status?.source === "esp32_band" && (
                  <span className="badge badge-info" style={{ fontSize: 10, padding: "1px 5px" }}>
                    ESP32
                  </span>
                )}
                {item.device_status?.source === "live_camera_hybrid" && (
                  <span className="badge badge-ok" style={{ fontSize: 10, padding: "1px 5px" }}>
                    CAM
                  </span>
                )}
                {item.news2_reference_score !== null && item.news2_reference_score !== undefined && (
                  <span
                    className="badge badge-muted num"
                    style={{ fontSize: 10, padding: "1px 5px" }}
                    title="Illustrative NEWS2-inspired score (omits AVPU and supplemental O2)"
                  >
                    NEWS2-ref {item.news2_reference_score}
                  </span>
                )}
                {item.device_status?.battery_pct !== null && item.device_status?.battery_pct !== undefined && (
                  <span
                    className={`badge num ${item.device_status.battery_pct <= 20 ? "badge-warning" : "badge-muted"}`}
                    style={{ fontSize: 10, padding: "1px 5px" }}
                  >
                    {item.device_status.battery_pct.toFixed(0)}%
                  </span>
                )}
              </div>

              <div className="roster-vitals num">
                <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
                  <span className={activityBadge(activity)}>{activity.toUpperCase()}</span>
                  {item.offline && (
                    <span className="badge badge-warning" title="Edge device buffering locally">
                      <WifiOff size={10} />
                      {item.buffered_packets} queued
                    </span>
                  )}
                </div>

                {pkt ? (
                  <span>
                    HR <strong>{pkt.hr.toFixed(0)}</strong> | SpO2{" "}
                    <strong>{pkt.spo2.toFixed(1)}%</strong>
                  </span>
                ) : (
                  <span style={{ color: "#94a3b8" }}>Awaiting stream</span>
                )}
              </div>
            </button>
          );
        })}
      </div>
    </aside>
  );
};
