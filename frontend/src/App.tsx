import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiAuthError,
  acknowledgeAlert,
  fetchAlerts,
  fetchPatientDetail,
  fetchPatients,
  getApiToken,
  injectScenario,
  openDashboardSocket,
  resolveAlert,
  setApiToken,
  setDemoSpeed,
  startDemo,
  stopDemo,
  toggleOutage,
} from "./api/client";
import { AlertQueue } from "./components/AlertQueue";
import { CaregiverView } from "./components/CaregiverView";
import { DemoControlBar } from "./components/DemoControlBar";
import { LiveCameraPanel } from "./components/LiveCameraPanel";
import { PatientDetailView } from "./components/PatientDetailView";
import { RiskRoster } from "./components/RiskRoster";
import type {
  AlertRecord,
  DemoStats,
  PatientDetailResponse,
  PatientSummary,
  ViewMode,
} from "./types";

const INITIAL_DEMO_STATS: DemoStats = {
  running: false,
  step: 0,
  total_steps: 240,
  speed: 1.5,
  sim_time: null,
  offline_patients: [],
  context_blind_false_alerts: 0,
  activity_aware_suppressed: 0,
  live_pose_mode: "simulated",
};

export function App() {
  const [tokenInput, setTokenInput] = useState<string>("");
  const [tokenError, setTokenError] = useState<string | null>(null);
  const [authRequired, setAuthRequired] = useState<boolean>(() => !getApiToken());
  const [patients, setPatients] = useState<PatientSummary[]>([]);
  const [selectedPatientId, setSelectedPatientId] = useState<string>("patient-01");
  const [detail, setDetail] = useState<PatientDetailResponse | null>(null);
  const [alerts, setAlerts] = useState<AlertRecord[]>([]);
  const [demoStats, setDemoStats] = useState<DemoStats>(INITIAL_DEMO_STATS);
  const [wsConnected, setWsConnected] = useState<boolean>(false);
  const [speed, setSpeed] = useState<number>(2);
  const [selectedScenario, setSelectedScenario] = useState<string>("resting_tachycardia");
  const [showCameraPanel, setShowCameraPanel] = useState<boolean>(false);
  const [viewMode, setViewMode] = useState<ViewMode>("clinician");
  const [loadingDetail, setLoadingDetail] = useState<boolean>(false);
  const [busy, setBusy] = useState<boolean>(false);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);

  const selectedRef = useRef(selectedPatientId);
  selectedRef.current = selectedPatientId;
  const inFlightRef = useRef(false);
  const lastFetchAtRef = useRef(0);
  const requestSeqRef = useRef(0);

  const refreshAll = useCallback(async (targetId?: string, force = false) => {
    const now = Date.now();
    if (!force && inFlightRef.current) {
      return;
    }
    if (!force && now - lastFetchAtRef.current < 380) {
      return;
    }
    inFlightRef.current = true;
    lastFetchAtRef.current = now;
    const reqId = ++requestSeqRef.current;

    try {
      const pid = targetId || selectedRef.current;
      const [pRes, aRes] = await Promise.all([fetchPatients(), fetchAlerts()]);
      if (reqId !== requestSeqRef.current) {
        return;
      }
      setPatients(pRes.patients);
      setDemoStats(pRes.demo_stats);
      setAlerts(aRes.alerts);
      setAuthRequired(false);
      setTokenError(null);
      setErrorBanner(null);

      if (pid) {
        const dRes = await fetchPatientDetail(pid, 120);
        if (reqId === requestSeqRef.current || pid === selectedRef.current) {
          setDetail(dRes);
        }
      }
    } catch (err) {
      if (err instanceof ApiAuthError) {
        setAuthRequired(true);
        if (getApiToken()) {
          setTokenError("Invalid bearer API token. Check .env RPM_API_TOKEN and try again.");
        }
      } else if (err instanceof Error) {
        setErrorBanner(err.message);
      }
    } finally {
      inFlightRef.current = false;
    }
  }, []);

  useEffect(() => {
    if (authRequired) return;
    setLoadingDetail(true);
    void refreshAll(selectedPatientId, true).finally(() => setLoadingDetail(false));
  }, [authRequired, selectedPatientId, refreshAll]);

  // WebSocket live updates with automatic reconnect + steady 2.5s sync fallback
  useEffect(() => {
    if (authRequired) return;
    let disposed = false;
    let ws: WebSocket | null = null;
    let reconnectTimer: number | undefined;

    const connect = () => {
      if (disposed) return;
      ws = openDashboardSocket(
        () => {
          void refreshAll();
        },
        (connected) => {
          if (disposed) return;
          setWsConnected(connected);
          if (!connected) {
            window.clearTimeout(reconnectTimer);
            reconnectTimer = window.setTimeout(connect, 3000);
          }
        }
      );
    };

    connect();
    const interval = window.setInterval(() => {
      void refreshAll();
    }, 2500);
    return () => {
      disposed = true;
      window.clearTimeout(reconnectTimer);
      window.clearInterval(interval);
      ws?.close();
    };
  }, [authRequired, refreshAll]);

  const handleTokenSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setTokenError(null);
    setApiToken(tokenInput);
    setAuthRequired(false);
    void refreshAll(selectedRef.current, true);
  };

  const selectedPatient =
    patients.find((p) => p.profile.patient_id === selectedPatientId) || patients[0] || null;

  const runAction = async (fn: () => Promise<void>) => {
    setBusy(true);
    try {
      await fn();
      await refreshAll(selectedRef.current, true);
    } catch (err) {
      if (err instanceof Error) setErrorBanner(err.message);
    } finally {
      setBusy(false);
    }
  };

  if (authRequired) {
    return (
      <div className="app-shell">
        <div className="clinical-notice">
          <div>
            <strong>CLINICAL DECISION SUPPORT NOTICE:</strong> Decision support only, not a
            diagnosis. Supports qualified healthcare professionals.
          </div>
        </div>
        <form className="token-gate" onSubmit={handleTokenSubmit}>
          <h2 style={{ margin: 0, fontSize: 18 }}>Connect to ReMotion-RPM Backend</h2>
          <p style={{ margin: 0, fontSize: 13, color: "#475569", lineHeight: 1.5 }}>
            Enter your API bearer token (configured in <code>.env</code> as{" "}
            <code>RPM_API_TOKEN</code> or generated via <code>run.py</code>).
          </p>
          <input
            type="password"
            className="text-input"
            placeholder="Enter bearer API token"
            value={tokenInput}
            onChange={(e) => setTokenInput(e.target.value)}
            required
          />
          {tokenError && (
            <div style={{ fontSize: 12, color: "#dc2626", fontWeight: 600 }}>{tokenError}</div>
          )}
          <button type="submit" className="btn btn-primary" style={{ justifyContent: "center" }}>
            Connect Dashboard
          </button>
        </form>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <DemoControlBar
        demoStats={demoStats}
        selectedPatient={selectedPatient}
        wsConnected={wsConnected}
        speed={speed}
        selectedScenario={selectedScenario}
        showCameraPanel={showCameraPanel}
        viewMode={viewMode}
        busy={busy}
        onSpeedChange={(newSpeed) => {
          setSpeed(newSpeed);
          if (demoStats.running) {
            void setDemoSpeed(newSpeed).catch(() => undefined);
          }
        }}
        onScenarioChange={setSelectedScenario}
        onStartDemo={() => void runAction(async () => { await startDemo(speed, true); })}
        onStopDemo={() => void runAction(async () => { await stopDemo(); })}
        onToggleOutage={() =>
          selectedPatient &&
          void runAction(async () => {
            await toggleOutage(selectedPatient.profile.patient_id, !selectedPatient.offline);
          })
        }
        onInjectScenario={() =>
          selectedPatient &&
          void runAction(async () => {
            await injectScenario(selectedPatient.profile.patient_id, selectedScenario, 8);
          })
        }
        onToggleCameraPanel={() => setShowCameraPanel((prev) => !prev)}
        onViewModeChange={setViewMode}
      />

      {errorBanner && (
        <div
          style={{
            background: "#fef2f2",
            color: "#991b1b",
            borderBottom: "1px solid #fecaca",
            padding: "6px 18px",
            fontSize: 12,
          }}
        >
          {errorBanner}
        </div>
      )}

      {showCameraPanel && (
        <LiveCameraPanel
          poseMode={demoStats.live_pose_mode}
          contextBlindAvoided={demoStats.activity_aware_suppressed}
          onPoseModeChange={(mode) => {
            setDemoStats((prev) => ({ ...prev, live_pose_mode: mode }));
            setSelectedPatientId("patient-01");
            void refreshAll("patient-01", true);
          }}
          onInjectScenario={(pid, scenario) =>
            void runAction(async () => {
              setSelectedPatientId(pid);
              await injectScenario(pid, scenario, 8);
            })
          }
        />
      )}

      <main className="workbench">
        <RiskRoster
          patients={patients}
          selectedPatientId={selectedPatientId}
          onSelectPatient={setSelectedPatientId}
        />

        {viewMode === "caregiver" ? (
          <CaregiverView
            detail={detail}
            alerts={alerts}
            onAcknowledge={(id) => void runAction(async () => { await acknowledgeAlert(id); })}
          />
        ) : (
          <>
            <PatientDetailView detail={detail} loading={loadingDetail} />

            <AlertQueue
              alerts={alerts}
              onSelectPatient={setSelectedPatientId}
              onAcknowledge={(id) => void runAction(async () => { await acknowledgeAlert(id); })}
              onResolve={(id, note) =>
                void runAction(async () => {
                  await resolveAlert(id, "Clinician On Duty", note);
                })
              }
            />
          </>
        )}
      </main>
    </div>
  );
}

export default App;
