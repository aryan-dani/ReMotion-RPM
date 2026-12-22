import React, { useState } from "react";
import { CheckCircle2, Eye } from "lucide-react";
import type { AlertRecord } from "../types";

interface AlertQueueProps {
  alerts: AlertRecord[];
  onSelectPatient: (patientId: string) => void;
  onAcknowledge: (alertId: string) => void;
  onResolve: (alertId: string, note?: string) => void;
}

function tierBadge(tier: AlertRecord["tier"]): string {
  if (tier === "critical") return "badge badge-critical";
  if (tier === "warning") return "badge badge-warning";
  return "badge badge-info";
}

function statusBadge(status: AlertRecord["status"]): string {
  if (status === "active") return "badge badge-critical";
  if (status === "acknowledged") return "badge badge-warning";
  return "badge badge-ok";
}

export const AlertQueue: React.FC<AlertQueueProps> = ({
  alerts,
  onSelectPatient,
  onAcknowledge,
  onResolve,
}) => {
  const [statusFilter, setStatusFilter] = useState<string>("open");
  const [tierFilter, setTierFilter] = useState<string>("all");
  const [notesByAlert, setNotesByAlert] = useState<Record<string, string>>({});

  const filtered = alerts.filter((a) => {
    if (statusFilter === "open" && a.status !== "active" && a.status !== "acknowledged") {
      return false;
    }
    if (statusFilter !== "open" && statusFilter !== "all" && a.status !== statusFilter) {
      return false;
    }
    if (tierFilter !== "all" && a.tier !== tierFilter) {
      return false;
    }
    return true;
  });

  return (
    <aside className="panel col-alerts">
      <div className="panel-header">
        <h2>Alert Queue</h2>
        <span className="badge badge-muted num">{filtered.length} shown</span>
      </div>

      <div
        style={{
          padding: "8px 12px",
          borderBottom: "1px solid #e2e8f0",
          display: "flex",
          gap: 6,
          background: "#fff",
        }}
      >
        <select
          aria-label="Filter alert status"
          className="select-input"
          style={{ flex: 1 }}
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
        >
          <option value="open">Open (Active + Ack)</option>
          <option value="active">Active Only</option>
          <option value="acknowledged">Acknowledged</option>
          <option value="resolved">Resolved</option>
          <option value="auto_resolved">Auto-Resolved</option>
          <option value="all">All Statuses</option>
        </select>

        <select
          aria-label="Filter alert tier"
          className="select-input"
          value={tierFilter}
          onChange={(e) => setTierFilter(e.target.value)}
        >
          <option value="all">All Tiers</option>
          <option value="critical">Critical</option>
          <option value="warning">Warning</option>
          <option value="info">Info</option>
        </select>
      </div>

      <div className="alert-list">
        {filtered.length === 0 ? (
          <div style={{ padding: 20, fontSize: 12, color: "#64748b", textAlign: "center" }}>
            No alerts match current filter.
          </div>
        ) : (
          filtered.map((a) => (
            <article key={a.alert_id} className={`alert-card tier-${a.tier}`}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                <div style={{ display: "flex", gap: 5, alignItems: "center", flexWrap: "wrap" }}>
                  <span className={tierBadge(a.tier)}>{a.tier.toUpperCase()}</span>
                  <span className={statusBadge(a.status)}>
                    {a.status.replace("_", " ").toUpperCase()}
                  </span>
                  {a.is_maintenance && (
                    <span className="badge badge-muted">DEVICE</span>
                  )}
                  {!a.is_maintenance && a.news2_score !== null && a.news2_score !== undefined && (
                    <span
                      className="badge badge-muted num"
                      title="Illustrative NEWS2-inspired score omitting AVPU and supplemental O2"
                    >
                      NEWS2-ref {a.news2_score}
                    </span>
                  )}
                </div>
                <span className="num" style={{ fontSize: 11, fontWeight: 700, color: "#334155" }}>
                  Risk {a.risk_score}
                </span>
              </div>

              <div className="alert-title">
                <button
                  type="button"
                  onClick={() => onSelectPatient(a.patient_id)}
                  style={{
                    background: "none",
                    border: "none",
                    padding: 0,
                    fontWeight: 700,
                    color: "#0f766e",
                    cursor: "pointer",
                    marginRight: 6,
                    fontSize: 13,
                  }}
                >
                  {a.patient_name}:
                </button>
                {a.title}
              </div>

              <div className="alert-explanation">{a.explanation}</div>

              <div className="signal-tags num">
                <span className="signal-tag">context: {a.activity_context}</span>
                {a.signal_breakdown.map((s, idx) => (
                  <span key={idx} className="signal-tag">
                    {s}
                  </span>
                ))}
              </div>

              {a.resolution_note && (
                <div style={{ fontSize: 11, color: "#065f46", background: "#ecfdf5", padding: "4px 7px", borderRadius: 5 }}>
                  Resolution note: {a.resolution_note}
                </div>
              )}

              {(a.status === "active" || a.status === "acknowledged") && (
                <input
                  type="text"
                  className="text-input"
                  aria-label="Resolution note"
                  placeholder="Optional resolution note (e.g. Verified resting, advised hydration)"
                  value={notesByAlert[a.alert_id] || ""}
                  onChange={(e) =>
                    setNotesByAlert((prev) => ({ ...prev, [a.alert_id]: e.target.value }))
                  }
                  style={{ fontSize: 11, padding: "4px 7px" }}
                />
              )}

              <div className="alert-actions">
                <span className="num" style={{ fontSize: 11, color: "#64748b" }}>
                  Hits: {a.occurrences} | Suppressed: {a.suppressed_duplicates}
                </span>

                <div style={{ display: "flex", gap: 5 }}>
                  {a.status === "active" && (
                    <button
                      type="button"
                      className="btn"
                      onClick={() => onAcknowledge(a.alert_id)}
                    >
                      <Eye size={12} />
                      Ack
                    </button>
                  )}
                  {(a.status === "active" || a.status === "acknowledged") && (
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => onResolve(a.alert_id, notesByAlert[a.alert_id])}
                    >
                      <CheckCircle2 size={12} />
                      Resolve
                    </button>
                  )}
                </div>
              </div>
            </article>
          ))
        )}
      </div>
    </aside>
  );
};
