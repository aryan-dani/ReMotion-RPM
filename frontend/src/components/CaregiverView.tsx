import React from "react";
import { AlertTriangle, Battery, CheckCircle2, HeartHandshake, PhoneCall, WifiOff } from "lucide-react";
import type { AlertRecord, PatientDetailResponse } from "../types";

interface CaregiverViewProps {
  detail: PatientDetailResponse | null;
  alerts: AlertRecord[];
  onAcknowledge: (alertId: string) => void;
}

function describeActivity(state: string, name: string): string {
  const first = name.split(" ")[0];
  if (state === "exercise") {
    return `${first} is currently doing physiotherapy exercises, so a higher heart rate is expected and normal.`;
  }
  if (state === "walking") {
    return `${first} is walking right now. Moderate increases in heart rate and breathing are normal.`;
  }
  if (state === "recovery") {
    return `${first} just finished activity and is cooling down.`;
  }
  if (state === "fall") {
    return `A possible fall was detected for ${first}. Please check on them right away.`;
  }
  return `${first} is resting quietly right now.`;
}

function plainAlertTitle(ruleKey: string): string {
  switch (ruleKey) {
    case "fall_detected":
      return "Possible Fall Detected";
    case "spo2_desaturation":
      return "Low Oxygen Level";
    case "resting_tachycardia":
      return "High Heart Rate While Resting";
    case "resting_bradycardia":
      return "Low Heart Rate While Resting";
    case "respiratory_rate_abnormal":
      return "Unusual Breathing Rate";
    case "fever_onset":
      return "Temperature Higher Than Usual";
    case "abnormal_hr_recovery":
      return "Slow Recovery After Exercise";
    case "rom_decline":
      return "Smaller Exercise Movement Than Usual";
    case "sensor_detached":
      return "Band Strap May Be Loose";
    case "battery_low":
      return "Wearable Band Battery Low";
    case "device_offline_too_long":
      return "Band Offline: Check Wi-Fi";
    case "multi_signal_escalation":
      return "Multiple Urgent Changes Detected";
    case "early_deterioration_trend":
      return "Early Gradual Change in Vitals";
    default:
      return "Health Change Worth Checking";
  }
}

export const CaregiverView: React.FC<CaregiverViewProps> = ({
  detail,
  alerts,
  onAcknowledge,
}) => {
  if (!detail) {
    return (
      <section className="panel" style={{ padding: 24, color: "#64748b", gridColumn: "2 / -1" }}>
        Select a family member or patient on the left to view a plain-language summary.
      </section>
    );
  }

  const { profile, telemetry, device_status: dev } = detail;
  const latest = telemetry.length > 0 ? telemetry[telemetry.length - 1] : null;
  const first = profile.name.split(" ")[0];
  const openAlerts = alerts.filter(
    (a) =>
      a.patient_id === profile.patient_id &&
      (a.status === "active" || a.status === "acknowledged")
  );
  const clinicalOpen = openAlerts.filter((a) => !a.is_maintenance);
  const hasCritical = clinicalOpen.some((a) => a.tier === "critical");
  const hasWarning = clinicalOpen.some((a) => a.tier === "warning");

  const statusTone = hasCritical ? "critical" : hasWarning ? "warning" : "ok";
  const statusHeadline = hasCritical
    ? `Call clinic or check on ${first} now`
    : hasWarning
    ? `${first} has a change worth checking`
    : `${first} looks steady right now`;

  const reminders: string[] = [];
  if (dev.offline) {
    reminders.push(
      `The wearable band is offline (${dev.buffered_packets} readings saved on device). Check Wi-Fi or move closer to the router.`
    );
  }
  if (dev.battery_pct !== null && dev.battery_pct <= 25) {
    reminders.push(`Band battery is at ${dev.battery_pct.toFixed(0)}%. Please charge it tonight.`);
  }
  if (dev.sensor_health && !dev.sensor_health.ppg_ok) {
    reminders.push("The heart/oxygen sensor lost clean contact. Gently tighten or reposition the band.");
  }

  return (
    <div style={{ gridColumn: "2 / -1", display: "flex", flexDirection: "column", gap: 14 }}>
      <section className="panel">
        <div
          style={{
            padding: "16px 18px",
            background:
              statusTone === "critical"
                ? "#fef2f2"
                : statusTone === "warning"
                ? "#fffbeb"
                : "#ecfdf5",
            borderBottom: "1px solid #e2e8f0",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            flexWrap: "wrap",
            gap: 10,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            {statusTone === "critical" ? (
              <PhoneCall size={22} color="#dc2626" />
            ) : statusTone === "warning" ? (
              <AlertTriangle size={22} color="#d97706" />
            ) : (
              <CheckCircle2 size={22} color="#059669" />
            )}
            <div>
              <h2 style={{ margin: 0, fontSize: 18, color: "#0f172a" }}>{statusHeadline}</h2>
              <div style={{ fontSize: 13, color: "#334155", marginTop: 2 }}>
                {describeActivity(latest?.pose_context.activity_state || "rest", profile.name)}
              </div>
            </div>
          </div>
          <span className="badge badge-info" style={{ fontSize: 12 }}>
            <HeartHandshake size={13} />
            Caregiver Companion View
          </span>
        </div>

        <div className="kpi-grid num">
          <div className="kpi-box">
            <div className="kpi-label">Heart Rate</div>
            <div className="kpi-val">{latest ? `${latest.hr.toFixed(0)} bpm` : "--"}</div>
            <div className="kpi-sub">Usual rest: ~{profile.resting_hr}</div>
          </div>
          <div className="kpi-box">
            <div className="kpi-label">Oxygen (SpO2)</div>
            <div className="kpi-val">{latest ? `${latest.spo2.toFixed(0)}%` : "--"}</div>
            <div className="kpi-sub">Usual rest: ~{profile.resting_spo2}%</div>
          </div>
          <div className="kpi-box">
            <div className="kpi-label">Temperature</div>
            <div className="kpi-val">{latest ? `${latest.temp_c.toFixed(1)} C` : "--"}</div>
            <div className="kpi-sub">Usual rest: ~{profile.resting_temp_c} C</div>
          </div>
          <div className="kpi-box">
            <div className="kpi-label">Band Battery</div>
            <div className="kpi-val">
              {dev.battery_pct !== null ? `${dev.battery_pct.toFixed(0)}%` : "--"}
            </div>
            <div className="kpi-sub">{dev.offline ? "Offline (saving locally)" : "Connected"}</div>
          </div>
        </div>
      </section>

      <div className="split-two">
        <section className="panel">
          <div className="panel-header">
            <h2>Things to Check</h2>
            <span className="badge badge-muted num">{openAlerts.length} open</span>
          </div>
          <div className="forecast-box">
            {openAlerts.length === 0 ? (
              <div style={{ fontSize: 13, color: "#059669" }}>
                No active health alerts for {first}. Continue the normal daily plan.
              </div>
            ) : (
              openAlerts.map((a) => (
                <div
                  key={a.alert_id}
                  style={{
                    border: "1px solid #e2e8f0",
                    borderRadius: 8,
                    padding: 10,
                    background: a.is_maintenance ? "#f8fafc" : a.tier === "critical" ? "#fef2f2" : "#fffbeb",
                    display: "flex",
                    flexDirection: "column",
                    gap: 6,
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <strong style={{ fontSize: 13 }}>{plainAlertTitle(a.rule_key)}</strong>
                    <span className={`badge ${a.is_maintenance ? "badge-info" : a.tier === "critical" ? "badge-critical" : "badge-warning"}`}>
                      {a.is_maintenance ? "BAND CHECK" : a.tier.toUpperCase()}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: "#334155", lineHeight: 1.45 }}>
                    {a.is_maintenance
                      ? a.explanation
                      : a.tier === "critical"
                      ? "Check on the patient directly and contact the care team or emergency services if symptoms look serious."
                      : "Keep an eye on how they feel, re-check after resting, and call the clinic if it continues."}
                  </div>
                  {a.status === "active" && (
                    <div>
                      <button
                        type="button"
                        className="btn"
                        onClick={() => onAcknowledge(a.alert_id)}
                      >
                        I have seen this
                      </button>
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <h2>Band &amp; Daily Care Reminders</h2>
          </div>
          <div className="forecast-box" style={{ fontSize: 13, color: "#334155" }}>
            {reminders.length === 0 ? (
              <div style={{ display: "flex", alignItems: "center", gap: 8, color: "#059669" }}>
                <Battery size={16} />
                Band battery, sensor contact, and Wi-Fi link all look healthy.
              </div>
            ) : (
              reminders.map((r, i) => (
                <div key={i} style={{ display: "flex", alignItems: "flex-start", gap: 8 }}>
                  <WifiOff size={15} color="#d97706" style={{ marginTop: 2, flexShrink: 0 }} />
                  <span>{r}</span>
                </div>
              ))
            )}
            <div style={{ fontSize: 11, color: "#64748b", marginTop: 6, lineHeight: 1.45 }}>
              Reminder: ReMotion-RPM supports caregivers and clinicians. It is not a medical
              diagnosis and never replaces calling a doctor when someone feels unwell.
            </div>
          </div>
        </section>
      </div>
    </div>
  );
};
