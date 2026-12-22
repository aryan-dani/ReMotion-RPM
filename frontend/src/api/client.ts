import type {
  AlertRecord,
  DemoStats,
  PatientDetailResponse,
  PatientSummary,
  PoseContextFrame,
} from "../types";

const TOKEN_STORAGE_KEY = "rpm_api_token";

export function getApiToken(): string {
  const envToken = (import.meta.env.VITE_RPM_API_TOKEN as string | undefined) || "";
  if (typeof window !== "undefined") {
    const saved = window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
    if (saved && saved.trim().length > 0) {
      return saved.trim();
    }
  }
  return envToken.trim();
}

export function setApiToken(token: string): void {
  if (typeof window !== "undefined") {
    if (token.trim()) {
      window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token.trim());
    } else {
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  }
}

export class ApiAuthError extends Error {
  constructor(message = "Unauthorized: valid API token required") {
    super(message);
    this.name = "ApiAuthError";
  }
}

async function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getApiToken();
  const headers = new Headers(init.headers);
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(path, { ...init, headers });
  if (res.status === 401) {
    throw new ApiAuthError();
  }
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`API ${res.status}: ${text || res.statusText}`);
  }
  return (await res.json()) as T;
}

export async function fetchPatients(): Promise<{
  patients: PatientSummary[];
  demo_stats: DemoStats;
}> {
  return apiRequest("/api/patients");
}

export async function fetchPatientDetail(
  patientId: string,
  limit = 160
): Promise<PatientDetailResponse> {
  return apiRequest(`/api/patients/${encodeURIComponent(patientId)}/detail?limit=${limit}`);
}

export async function fetchAlerts(params?: {
  status?: string;
  tier?: string;
}): Promise<{ alerts: AlertRecord[] }> {
  const qs = new URLSearchParams();
  if (params?.status && params.status !== "all") qs.set("status", params.status);
  if (params?.tier && params.tier !== "all") qs.set("tier", params.tier);
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiRequest(`/api/alerts${suffix}`);
}

export async function acknowledgeAlert(
  alertId: string,
  clinician = "Clinician On Duty"
): Promise<{ alert: AlertRecord }> {
  return apiRequest(`/api/alerts/${encodeURIComponent(alertId)}/acknowledge`, {
    method: "POST",
    body: JSON.stringify({ clinician }),
  });
}

export async function resolveAlert(
  alertId: string,
  clinician = "Clinician On Duty",
  note?: string
): Promise<{ alert: AlertRecord }> {
  return apiRequest(`/api/alerts/${encodeURIComponent(alertId)}/resolve`, {
    method: "POST",
    body: JSON.stringify({ clinician, note: note && note.trim() ? note.trim() : undefined }),
  });
}

export async function exportPatientSummary(
  patientId: string,
  format: "csv" | "json" = "csv"
): Promise<void> {
  const token = getApiToken();
  const headers = new Headers();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const res = await fetch(
    `/api/patients/${encodeURIComponent(patientId)}/export?format=${format}`,
    { headers }
  );
  if (res.status === 401) {
    throw new ApiAuthError();
  }
  if (!res.ok) {
    throw new Error(`Export failed (${res.status})`);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${patientId}_shift_summary.${format}`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export async function startDemo(speed = 1.5, reset = true): Promise<{ demo_stats: DemoStats }> {
  return apiRequest("/api/simulator/demo/start", {
    method: "POST",
    body: JSON.stringify({ speed, reset, prewarm: true }),
  });
}

export async function stopDemo(): Promise<{ demo_stats: DemoStats }> {
  return apiRequest("/api/simulator/demo/stop", { method: "POST" });
}

export async function setDemoSpeed(speed: number): Promise<{ demo_stats: DemoStats }> {
  return apiRequest("/api/simulator/demo/speed", {
    method: "POST",
    body: JSON.stringify({ speed }),
  });
}

export async function toggleOutage(
  patientId: string,
  offline: boolean
): Promise<{ patient_id: string; offline: boolean; buffered: number; replayed: number }> {
  return apiRequest("/api/simulator/demo/outage", {
    method: "POST",
    body: JSON.stringify({ patient_id: patientId, offline }),
  });
}

export async function injectScenario(
  patientId: string,
  scenario: string,
  durationTicks = 8
): Promise<{ patient_id: string; scenario: string; duration_ticks: number }> {
  return apiRequest("/api/simulator/demo/inject", {
    method: "POST",
    body: JSON.stringify({
      patient_id: patientId,
      scenario,
      duration_ticks: durationTicks,
    }),
  });
}

export async function setPoseMode(
  mode: "simulated" | "camera"
): Promise<{ live_pose_mode: "simulated" | "camera" }> {
  return apiRequest("/api/pose/mode", {
    method: "POST",
    body: JSON.stringify({ mode }),
  });
}

export async function pushLivePose(
  frame: PoseContextFrame,
  patientId = "patient-01"
): Promise<{ accepted: boolean; emitted_telemetry: boolean; context_blind_false_alerts: number }> {
  return apiRequest(`/api/pose/live?patient_id=${encodeURIComponent(patientId)}`, {
    method: "POST",
    body: JSON.stringify(frame),
  });
}

export function openDashboardSocket(
  onEvent: (msg: { type: string; payload: unknown }) => void,
  onStatusChange: (connected: boolean) => void
): WebSocket | null {
  const token = getApiToken();
  if (!token || typeof window === "undefined") {
    onStatusChange(false);
    return null;
  }
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const wsUrl = `${proto}//${window.location.host}/ws/dashboard?token=${encodeURIComponent(token)}`;
  const ws = new WebSocket(wsUrl);
  ws.onopen = () => onStatusChange(true);
  ws.onclose = () => onStatusChange(false);
  ws.onerror = () => onStatusChange(false);
  ws.onmessage = (ev) => {
    try {
      const parsed = JSON.parse(ev.data as string) as { type: string; payload: unknown };
      onEvent(parsed);
    } catch {
      // Ignore malformed socket frames
    }
  };
  return ws;
}
