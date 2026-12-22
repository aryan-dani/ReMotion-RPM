import React, { useMemo } from "react";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { exportPatientSummary } from "../api/client";
import { BandStatusCard } from "./BandStatusCard";
import { RomQualityChart } from "./RomQualityChart";
import type { BaselineBand, PatientDetailResponse, TelemetryPacket } from "../types";

interface PatientDetailViewProps {
  detail: PatientDetailResponse | null;
  loading: boolean;
}

interface ChartPoint {
  idx: number;
  label: string;
  hr: number | null;
  hrProj: number | null;
  hrLow: number;
  hrBandWidth: number;
  hrRef: number;
  spo2: number | null;
  spo2Proj: number | null;
  temp_c: number | null;
  rom_deg: number | null;
  activity: string;
  buffered: boolean;
}

function resolveBand(
  detail: PatientDetailResponse,
  state: string
): { center: number; std: number } {
  const { profile, baselines } = detail;
  const regime = state === "walking" || state === "exercise" ? state : "rest";
  const band: BaselineBand | undefined = baselines[regime];
  if (band && band.warmed_up && band.stats.hr) {
    return { center: band.stats.hr.ewma, std: band.stats.hr.std };
  }
  if (regime === "exercise") {
    return { center: Math.max(profile.resting_hr + 30, profile.exercise_hr_peak - 4), std: 6.5 };
  }
  if (regime === "walking") {
    return { center: profile.resting_hr + 24, std: 6.0 };
  }
  return { center: profile.resting_hr, std: 4.5 };
}

function computeShadeRegions(
  points: ChartPoint[],
  predicate: (p: ChartPoint) => string | null
): Array<{ x1: string; x2: string; key: string }> {
  const regions: Array<{ x1: string; x2: string; key: string }> = [];
  let start: string | null = null;
  let activeKey: string | null = null;

  for (let i = 0; i < points.length; i++) {
    const key = predicate(points[i]);
    if (key && key === activeKey) {
      continue;
    }
    if (activeKey && start) {
      regions.push({ x1: start, x2: points[i - 1].label, key: activeKey });
    }
    if (key) {
      start = points[i].label;
      activeKey = key;
    } else {
      start = null;
      activeKey = null;
    }
  }
  if (activeKey && start && points.length > 0) {
    regions.push({ x1: start, x2: points[points.length - 1].label, key: activeKey });
  }
  return regions;
}

const ACTIVITY_FILLS: Record<string, string> = {
  walking: "#dbeafe",
  exercise: "#d1fae5",
  recovery: "#e0e7ff",
  fall: "#fee2e2",
};

export const PatientDetailView: React.FC<PatientDetailViewProps> = ({ detail, loading }) => {
  const chartData = useMemo(() => {
    if (!detail) return [];
    const slice: TelemetryPacket[] = detail.telemetry.slice(-90);
    const pts: ChartPoint[] = slice.map((pkt, i) => {
      const band = resolveBand(detail, pkt.pose_context.activity_state);
      const low = Math.max(35, Number((band.center - 2.7 * band.std).toFixed(1)));
      const high = Math.min(210, Number((band.center + 2.7 * band.std).toFixed(1)));
      const d = new Date(pkt.timestamp);
      const timeLabel = `${d.getUTCHours().toString().padStart(2, "0")}:${d
        .getUTCMinutes()
        .toString()
        .padStart(2, "0")}:${d.getUTCSeconds().toString().padStart(2, "0")}`;

      return {
        idx: i,
        label: timeLabel,
        hr: pkt.hr,
        hrProj: null,
        hrLow: low,
        hrBandWidth: Number(Math.max(1, high - low).toFixed(1)),
        hrRef: Number(band.center.toFixed(1)),
        spo2: pkt.spo2,
        spo2Proj: null,
        temp_c: pkt.temp_c,
        rom_deg: pkt.pose_context.activity_state === "exercise" ? pkt.pose_context.rom_deg : null,
        activity: pkt.pose_context.activity_state,
        buffered: pkt.buffered_offline,
      };
    });

    // Append dashed short-horizon damped Holt resting forecast tail when not mid-exertion
    if (
      pts.length > 0 &&
      detail.forecast &&
      (pts[pts.length - 1].activity === "rest" || pts[pts.length - 1].activity === "recovery")
    ) {
      const last = pts[pts.length - 1];
      last.hrProj = last.hr;
      last.spo2Proj = last.spo2;
      const fc = detail.forecast;
      const steps = 4;
      const totalSec = Math.max(4, fc.horizon_sim_sec || 24);
      for (let s = 1; s <= steps; s++) {
        const t = s / steps;
        const projHr = Number(
          ((last.hr || detail.profile.resting_hr) * (1 - t) + fc.projected_hr * t).toFixed(1)
        );
        const projSpo2 = Number(
          ((last.spo2 || detail.profile.resting_spo2) * (1 - t) + fc.projected_spo2 * t).toFixed(
            1
          )
        );
        pts.push({
          idx: pts.length,
          label: `+${Math.round(totalSec * t)}s`,
          hr: null,
          hrProj: projHr,
          hrLow: last.hrLow,
          hrBandWidth: last.hrBandWidth,
          hrRef: last.hrRef,
          spo2: null,
          spo2Proj: projSpo2,
          temp_c: null,
          rom_deg: null,
          activity: "forecast",
          buffered: false,
        });
      }
    }
    return pts;
  }, [detail]);

  const activityRegions = useMemo(
    () =>
      computeShadeRegions(chartData, (p) =>
        p.activity in ACTIVITY_FILLS ? p.activity : null
      ),
    [chartData]
  );

  const bufferedRegions = useMemo(
    () => computeShadeRegions(chartData, (p) => (p.buffered ? "buffered" : null)),
    [chartData]
  );

  if (loading && !detail) {
    return (
      <section className="panel" style={{ padding: 24, color: "#64748b" }}>
        Loading patient clinical telemetry...
      </section>
    );
  }

  if (!detail) {
    return (
      <section className="panel" style={{ padding: 24, color: "#64748b" }}>
        Select a patient from the ranked risk roster to inspect live telemetry.
      </section>
    );
  }

  const { profile, telemetry, baselines, forecast, gaps, device_status: devStatus } = detail;
  const latest = telemetry.length > 0 ? telemetry[telemetry.length - 1] : null;
  const warmupTags = ["rest", "walking", "exercise"].map((r) => {
    const b = baselines[r];
    return `${r}: ${b ? (b.warmed_up ? `warmed (${b.sample_count})` : `${b.sample_count}/18`) : "0/18"}`;
  });

  return (
    <div className="center-stack">
      <section className="panel">
        <div className="panel-header" style={{ flexWrap: "wrap" }}>
          <div>
            <h2>
              {profile.name} ({profile.age}y)
              {profile.beta_blocker && (
                <span className="badge badge-info" style={{ marginLeft: 8, verticalAlign: "middle" }}>
                  Beta-Blocker Adjusted
                </span>
              )}
              {detail.news2_reference_score !== null && (
                <span
                  className="badge badge-muted num"
                  style={{ marginLeft: 6, verticalAlign: "middle" }}
                  title="Illustrative NEWS2-inspired score omitting AVPU and supplemental O2"
                >
                  NEWS2-ref: {detail.news2_reference_score}
                </span>
              )}
            </h2>
            <div style={{ fontSize: 12, color: "#475569", marginTop: 2 }}>
              {profile.condition} | Exercise: <strong>{profile.primary_exercise}</strong> (Target
              ROM {profile.target_rom_deg} deg)
            </div>
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
            {warmupTags.map((tag) => (
              <span key={tag} className="badge badge-muted num">
                {tag}
              </span>
            ))}
            <button
              type="button"
              className="btn"
              onClick={() => void exportPatientSummary(profile.patient_id, "csv")}
            >
              Export CSV
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => void exportPatientSummary(profile.patient_id, "json")}
            >
              Export JSON
            </button>
          </div>
        </div>

        <div className="kpi-grid num">
          <div className="kpi-box">
            <div className="kpi-label">Heart Rate</div>
            <div className="kpi-val">{latest ? `${latest.hr.toFixed(0)} bpm` : "--"}</div>
            <div className="kpi-sub">
              Rest base {profile.resting_hr} | Peak {profile.exercise_hr_peak}
            </div>
          </div>
          <div className="kpi-box">
            <div className="kpi-label">SpO2</div>
            <div className="kpi-val">{latest ? `${latest.spo2.toFixed(1)}%` : "--"}</div>
            <div className="kpi-sub">Personal rest {profile.resting_spo2}%</div>
          </div>
          <div className="kpi-box">
            <div className="kpi-label">Temp / RR</div>
            <div className="kpi-val">
              {latest ? `${latest.temp_c.toFixed(1)} C` : "--"}
            </div>
            <div className="kpi-sub">
              RR {latest ? `${latest.rr.toFixed(1)}/m` : "--"} | BP{" "}
              {latest ? `${latest.systolic_bp.toFixed(0)}/${latest.diastolic_bp.toFixed(0)}` : "--"}
            </div>
          </div>
          <div className="kpi-box">
            <div className="kpi-label">ReMotion Pose Context</div>
            <div className="kpi-val" style={{ textTransform: "uppercase" }}>
              {latest ? latest.pose_context.activity_state : "IDLE"}
            </div>
            <div className="kpi-sub">
              ROM {latest ? `${latest.pose_context.rom_deg.toFixed(0)} deg` : "--"} | Reps{" "}
              {latest ? latest.pose_context.rep_count : 0} (Q{" "}
              {latest ? `${latest.pose_context.rep_quality.toFixed(0)}%` : "--"})
            </div>
          </div>
        </div>
      </section>

      <section className="panel chart-section">
        <div className="chart-title-row">
          <h3>Heart Rate vs Activity-Conditioned Personal Baseline Band</h3>
          <div className="legend-row">
            <span>
              <span className="legend-dot" style={{ background: "#0f172a" }} />
              Observed HR
            </span>
            <span>
              <span className="legend-dot" style={{ background: "#99f6e4" }} />
              Personal Activity Band (+/- 2.7z)
            </span>
            <span>
              <span className="legend-dot" style={{ background: "#d1fae5" }} />
              Exercise Shading
            </span>
            <span>
              <span className="legend-dot" style={{ background: "#dbeafe" }} />
              Walking Shading
            </span>
            <span>
              <span className="legend-dot" style={{ background: "#fef3c7" }} />
              Buffered Outage Replay
            </span>
          </div>
        </div>

        <div style={{ width: "100%", height: 245 }}>
          <ResponsiveContainer>
            <ComposedChart data={chartData} margin={{ top: 8, right: 14, left: -12, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey="label" tick={{ fontSize: 11, fill: "#64748b" }} minTickGap={22} />
              <YAxis domain={[45, 175]} tick={{ fontSize: 11, fill: "#64748b" }} />
              <Tooltip />
              {activityRegions.map((reg, i) => (
                <ReferenceArea
                  key={`${reg.key}-${i}`}
                  x1={reg.x1}
                  x2={reg.x2}
                  fill={ACTIVITY_FILLS[reg.key]}
                  fillOpacity={0.55}
                />
              ))}
              {bufferedRegions.map((reg, i) => (
                <ReferenceArea
                  key={`buf-${i}`}
                  x1={reg.x1}
                  x2={reg.x2}
                  fill="#fde68a"
                  fillOpacity={0.45}
                />
              ))}
              <Area
                type="monotone"
                dataKey="hrLow"
                stackId="band"
                stroke="none"
                fill="transparent"
                isAnimationActive={false}
              />
              <Area
                type="monotone"
                dataKey="hrBandWidth"
                stackId="band"
                stroke="none"
                fill="#5eead4"
                fillOpacity={0.38}
                name="Baseline Corridor"
                isAnimationActive={false}
              />
              <Line
                type="monotone"
                dataKey="hrRef"
                stroke="#0f766e"
                strokeDasharray="4 4"
                dot={false}
                strokeWidth={1.4}
                name="Expected Center"
                isAnimationActive={false}
              />
              <Line
                type="monotone"
                dataKey="hr"
                stroke="#0f172a"
                dot={false}
                strokeWidth={2.2}
                name="Heart Rate (bpm)"
                isAnimationActive={false}
              />
              <Line
                type="monotone"
                dataKey="hrProj"
                stroke="#dc2626"
                strokeDasharray="5 3"
                dot={{ r: 2 }}
                strokeWidth={2}
                name="Holt HR Forecast"
                isAnimationActive={false}
              />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      </section>

      <section className="panel chart-section">
        <div className="chart-title-row">
          <h3>SpO2 Saturation &amp; Core Temperature</h3>
          <div className="legend-row">
            <span>
              <span className="legend-dot" style={{ background: "#0284c7" }} />
              SpO2 (%)
            </span>
            <span>
              <span className="legend-dot" style={{ background: "#d97706" }} />
              Temp (C)
            </span>
            <span>
              <span className="legend-dot" style={{ background: "#059669" }} />
              Active Exercise Shading
            </span>
          </div>
        </div>

        <div style={{ width: "100%", height: 195 }}>
          <ResponsiveContainer>
            <ComposedChart data={chartData} margin={{ top: 8, right: 14, left: -12, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey="label" tick={{ fontSize: 11, fill: "#64748b" }} minTickGap={22} />
              <YAxis yAxisId="left" domain={[84, 101]} tick={{ fontSize: 11, fill: "#0284c7" }} />
              <YAxis
                yAxisId="right"
                orientation="right"
                domain={[35.5, 40.5]}
                tick={{ fontSize: 11, fill: "#d97706" }}
              />
              <Tooltip />
              {activityRegions
                .filter((r) => r.key === "exercise" || r.key === "fall")
                .map((reg, i) => (
                  <ReferenceArea
                    key={`spo2-act-${i}`}
                    yAxisId="left"
                    x1={reg.x1}
                    x2={reg.x2}
                    fill={ACTIVITY_FILLS[reg.key]}
                    fillOpacity={0.45}
                  />
                ))}
              <ReferenceLine
                yAxisId="left"
                y={91.5}
                stroke="#dc2626"
                strokeDasharray="3 3"
                label={{ value: "SpO2 91.5%", position: "insideTopLeft", fontSize: 10, fill: "#dc2626" }}
              />
              <ReferenceLine
                yAxisId="right"
                y={37.9}
                stroke="#b45309"
                strokeDasharray="3 3"
                label={{ value: "Temp 37.9 C", position: "insideTopRight", fontSize: 10, fill: "#b45309" }}
              />
              <Line
                yAxisId="left"
                type="monotone"
                dataKey="spo2"
                stroke="#0284c7"
                dot={false}
                strokeWidth={2.1}
                name="SpO2 (%)"
                isAnimationActive={false}
              />
              <Line
                yAxisId="left"
                type="monotone"
                dataKey="spo2Proj"
                stroke="#0284c7"
                strokeDasharray="4 4"
                dot={{ r: 2 }}
                strokeWidth={1.8}
                name="Forecast SpO2 (%)"
                isAnimationActive={false}
              />
              <Line
                yAxisId="right"
                type="monotone"
                dataKey="temp_c"
                stroke="#d97706"
                dot={false}
                strokeWidth={2.0}
                name="Temp (C)"
                isAnimationActive={false}
              />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      </section>

      <RomQualityChart
        telemetry={telemetry}
        targetRomDeg={profile.target_rom_deg}
        primaryExercise={profile.primary_exercise}
      />

      <BandStatusCard deviceId={profile.device_id} status={devStatus} />

      <div className="split-two">
        <section className="panel">
          <div className="panel-header">
            <h2>
              Holt Trend Forecast {forecast ? `(${forecast.horizon_label})` : ""}
            </h2>
            {forecast ? (
              <span
                className={`badge ${
                  forecast.trajectory === "deteriorating"
                    ? "badge-critical"
                    : forecast.trajectory === "improving"
                    ? "badge-ok"
                    : "badge-info"
                }`}
              >
                {forecast.trajectory.toUpperCase()} | EWS {forecast.early_warning_score}
              </span>
            ) : (
              <span className="badge badge-muted">Need &gt;= 6 samples</span>
            )}
          </div>
          <div className="forecast-box num">
            {forecast ? (
              <>
                <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
                  <span>
                    Proj HR: <strong>{forecast.projected_hr} bpm</strong>
                  </span>
                  <span>
                    Proj SpO2: <strong>{forecast.projected_spo2}%</strong>
                  </span>
                  <span>
                    Proj Temp: <strong>{forecast.projected_temp} C</strong>
                  </span>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
                  <span>
                    Proj ROM: <strong>{forecast.projected_rom} deg</strong>
                  </span>
                  <span>
                    Recovery Score: <strong>{forecast.recovery_score}/100</strong>
                  </span>
                  <span>
                    Est. Threshold ETA:{" "}
                    <strong>
                      {forecast.time_to_threshold_min !== null
                        ? `${forecast.time_to_threshold_min} min`
                        : "None"}
                    </strong>
                  </span>
                </div>
                <div style={{ fontSize: 11, color: "#64748b" }}>
                  {forecast.mapped_horizon_note}
                </div>
                <ul className="note-list">
                  {forecast.notes.map((n, idx) => (
                    <li key={idx}>{n}</li>
                  ))}
                </ul>
              </>
            ) : (
              <div style={{ fontSize: 12, color: "#64748b" }}>
                Streaming baseline warm-up before forecast generation.
              </div>
            )}
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <h2>Connectivity &amp; Data Gap Log</h2>
            <span className="badge badge-muted num">
              {gaps.length} gaps | {telemetry.filter((t) => t.buffered_offline).length} synced
            </span>
          </div>
          <div className="forecast-box num">
            {gaps.length === 0 ? (
              telemetry.some((t) => t.buffered_offline) ? (
                <div style={{ fontSize: 12, color: "#92400e" }}>
                  Recovered{" "}
                  <strong>{telemetry.filter((t) => t.buffered_offline).length}</strong> offline
                  buffered packets in order via EdgeClient store-and-forward with zero lost
                  readings (highlighted amber on chart).
                </div>
              ) : (
                <div style={{ fontSize: 12, color: "#64748b" }}>
                  No unrecovered sequence gaps detected. Toggle "Simulate Outage" above to verify
                  store-and-forward edge sync.
                </div>
              )
            ) : (
              <ul className="note-list">
                {gaps.slice(0, 5).map((g, idx) => (
                  <li key={idx}>
                    Gap {g.duration_seconds}s (seq {g.expected_seq_start}..{g.expected_seq_end}) |{" "}
                    Recovered: <strong>{g.recovered_packets}</strong> packets
                  </li>
                ))}
              </ul>
            )}
          </div>
        </section>
      </div>
    </div>
  );
};
