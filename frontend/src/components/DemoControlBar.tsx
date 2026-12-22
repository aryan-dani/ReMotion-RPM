import React from "react";
import {
  Activity,
  AlertTriangle,
  Camera,
  HeartHandshake,
  Play,
  ShieldCheck,
  Square,
  Stethoscope,
  Wifi,
  WifiOff,
  Zap,
} from "lucide-react";
import type { DemoStats, PatientSummary, ViewMode } from "../types";

interface DemoControlBarProps {
  demoStats: DemoStats;
  selectedPatient: PatientSummary | null;
  wsConnected: boolean;
  speed: number;
  selectedScenario: string;
  showCameraPanel: boolean;
  viewMode: ViewMode;
  busy: boolean;
  onSpeedChange: (speed: number) => void;
  onScenarioChange: (scenario: string) => void;
  onStartDemo: () => void;
  onStopDemo: () => void;
  onToggleOutage: () => void;
  onInjectScenario: () => void;
  onToggleCameraPanel: () => void;
  onViewModeChange: (mode: ViewMode) => void;
}

const SCENARIO_OPTIONS = [
  { value: "resting_tachycardia", label: "Resting Tachycardia" },
  { value: "resting_bradycardia", label: "Resting Bradycardia" },
  { value: "tachypnea", label: "Resting Tachypnea (RR)" },
  { value: "diastolic_hypertension", label: "Diastolic Hypertension" },
  { value: "spo2_desaturation", label: "SpO2 Desaturation" },
  { value: "fever_onset", label: "Fever Onset" },
  { value: "rom_decline", label: "ROM Decline" },
  { value: "fall_event", label: "Simulate Fall" },
  { value: "sensor_dropout", label: "Loose Strap (Dropout)" },
  { value: "artifact_noise", label: "Motion Artifact" },
];

export const DemoControlBar: React.FC<DemoControlBarProps> = ({
  demoStats,
  selectedPatient,
  wsConnected,
  speed,
  selectedScenario,
  showCameraPanel,
  viewMode,
  busy,
  onSpeedChange,
  onScenarioChange,
  onStartDemo,
  onStopDemo,
  onToggleOutage,
  onInjectScenario,
  onToggleCameraPanel,
  onViewModeChange,
}) => {
  const isOffline = selectedPatient?.offline ?? false;

  return (
    <>
      <div className="clinical-notice" role="status">
        <div>
          <strong>CLINICAL DECISION SUPPORT NOTICE:</strong> Decision support only, not a diagnosis.
          Simulated physiological telemetry intended to assist qualified healthcare professionals.
        </div>
        <div className="num" style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
            {wsConnected ? <Wifi size={13} color="#34d399" /> : <WifiOff size={13} color="#f87171" />}
            {wsConnected ? "WebSocket Live" : "HTTP Sync"}
          </span>
          <span>
            Sim Step: {demoStats.step}/{demoStats.total_steps}
          </span>
        </div>
      </div>

      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">
            <Activity size={18} />
          </div>
          <div>
            <h1>ReMotion-RPM</h1>
            <p>Activity-Aware Remote Patient Monitoring &amp; Early Warning</p>
          </div>
        </div>

        <div className="controls-row">
          <div
            className="ablation-pill num"
            title="False tachycardia/exertion alarms prevented by judging vitals against ReMotion activity state"
          >
            <ShieldCheck size={15} />
            <span>
              False Alarms Avoided vs Context-Blind:{" "}
              <strong>{demoStats.activity_aware_suppressed}</strong>
            </span>
          </div>

          <select
            aria-label="Simulation speed"
            className="select-input"
            value={speed}
            onChange={(e) => onSpeedChange(Number(e.target.value))}
          >
            <option value={1}>1x Speed</option>
            <option value={2}>2x Speed</option>
            <option value={4}>4x Speed</option>
          </select>

          {!demoStats.running ? (
            <button className="btn btn-primary" disabled={busy} onClick={onStartDemo}>
              <Play size={13} />
              Start Accelerated Demo
            </button>
          ) : (
            <button className="btn btn-danger" disabled={busy} onClick={onStopDemo}>
              <Square size={13} />
              Stop Demo
            </button>
          )}

          {selectedPatient && (
            <button
              className={`btn ${isOffline ? "btn-primary" : "btn-warn"}`}
              disabled={busy}
              onClick={onToggleOutage}
            >
              <WifiOff size={13} />
              {isOffline
                ? `Reconnect ${selectedPatient.profile.name.split(" ")[0]} (Flush)`
                : `Simulate Outage (${selectedPatient.profile.name.split(" ")[0]})`}
            </button>
          )}

          <select
            aria-label="Scenario to inject"
            className="select-input"
            value={selectedScenario}
            onChange={(e) => onScenarioChange(e.target.value)}
          >
            {SCENARIO_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>

          <button
            className="btn btn-danger"
            disabled={busy || !selectedPatient}
            onClick={onInjectScenario}
          >
            <Zap size={13} />
            Inject Event
          </button>

          <button
            className={`btn ${showCameraPanel ? "btn-primary" : ""}`}
            onClick={onToggleCameraPanel}
          >
            <Camera size={13} />
            {showCameraPanel ? "Hide Live Camera" : "Live Camera Demo"}
          </button>

          <div
            role="group"
            aria-label="Dashboard role view"
            style={{ display: "inline-flex", border: "1px solid #cbd5e1", borderRadius: 7, overflow: "hidden" }}
          >
            <button
              type="button"
              className={`btn ${viewMode === "clinician" ? "btn-primary" : ""}`}
              style={{ border: "none", borderRadius: 0 }}
              onClick={() => onViewModeChange("clinician")}
            >
              <Stethoscope size={13} />
              Clinician
            </button>
            <button
              type="button"
              className={`btn ${viewMode === "caregiver" ? "btn-primary" : ""}`}
              style={{ border: "none", borderRadius: 0 }}
              onClick={() => onViewModeChange("caregiver")}
            >
              <HeartHandshake size={13} />
              Caregiver
            </button>
          </div>
        </div>
      </header>
      {demoStats.offline_patients.length > 0 && (
        <div
          style={{
            background: "#fffbeb",
            borderBottom: "1px solid #fde68a",
            color: "#92400e",
            fontSize: 12,
            padding: "6px 18px",
            display: "flex",
            alignItems: "center",
            gap: 8,
          }}
        >
          <AlertTriangle size={14} />
          <span>
            Offline edge buffering active for:{" "}
            <strong>{demoStats.offline_patients.join(", ")}</strong>. Telemetry is queued locally and
            will replay in order upon reconnect.
          </span>
        </div>
      )}
    </>
  );
};
