import React from "react";
import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { TelemetryPacket } from "../types";

interface RomQualityChartProps {
  telemetry: TelemetryPacket[];
  targetRomDeg: number;
  primaryExercise: string;
}

export const RomQualityChart: React.FC<RomQualityChartProps> = ({
  telemetry,
  targetRomDeg,
  primaryExercise,
}) => {
  const exerciseRows = telemetry
    .filter((t) => t.pose_context.activity_state === "exercise" && t.pose_context.rom_deg > 5)
    .slice(-40)
    .map((t, idx) => {
      const d = new Date(t.timestamp);
      const label = `${d.getUTCHours().toString().padStart(2, "0")}:${d
        .getUTCMinutes()
        .toString()
        .padStart(2, "0")}:${d.getUTCSeconds().toString().padStart(2, "0")}`;
      return {
        idx,
        label,
        rom: t.pose_context.rom_deg,
        quality: t.pose_context.rep_quality,
        reps: t.pose_context.rep_count,
      };
    });

  return (
    <section className="panel chart-section">
      <div className="chart-title-row">
        <h3>
          ReMotion Exercise ROM &amp; Rep Quality ({primaryExercise.replace(/_/g, " ")})
        </h3>
        <div className="legend-row">
          <span>
            <span className="legend-dot" style={{ background: "#059669" }} />
            Active ROM (deg)
          </span>
          <span>
            <span className="legend-dot" style={{ background: "#bae6fd" }} />
            Rep Quality (%)
          </span>
          <span>Target: {targetRomDeg} deg</span>
        </div>
      </div>

      {exerciseRows.length === 0 ? (
        <div style={{ fontSize: 12, color: "#64748b", padding: "22px 0", textAlign: "center" }}>
          No active exercise reps recorded in the current window yet. ROM and form quality appear
          automatically during exercise sessions.
        </div>
      ) : (
        <div style={{ width: "100%", height: 175 }}>
          <ResponsiveContainer>
            <ComposedChart data={exerciseRows} margin={{ top: 8, right: 14, left: -12, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey="label" tick={{ fontSize: 10, fill: "#64748b" }} minTickGap={20} />
              <YAxis domain={[0, 140]} tick={{ fontSize: 11, fill: "#64748b" }} />
              <Tooltip />
              <ReferenceLine
                y={targetRomDeg}
                stroke="#0f766e"
                strokeDasharray="4 3"
              />
              <ReferenceLine
                y={Math.round(targetRomDeg * 0.72)}
                stroke="#dc2626"
                strokeDasharray="2 3"
              />
              <Bar
                dataKey="quality"
                fill="#bae6fd"
                barSize={10}
                name="Rep Quality (%)"
                isAnimationActive={false}
              />
              <Line
                type="monotone"
                dataKey="rom"
                stroke="#059669"
                strokeWidth={2.2}
                dot={{ r: 2.5 }}
                name="Active ROM (deg)"
                isAnimationActive={false}
              />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      )}
    </section>
  );
};
