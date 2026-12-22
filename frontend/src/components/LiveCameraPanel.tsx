import React, { useEffect, useRef, useState } from "react";
import { AlertTriangle, Camera, CameraOff, HeartPulse, ShieldAlert } from "lucide-react";
import { pushLivePose, setPoseMode } from "../api/client";
import {
  BrowserPoseTracker,
  REMOTION_EXERCISES,
  createPoseLandmarker,
  drawPoseSkeleton,
} from "../lib/pose/mediapipePose";
import type { PoseContextFrame } from "../types";

interface LiveCameraPanelProps {
  poseMode: "simulated" | "camera";
  contextBlindAvoided: number;
  onPoseModeChange: (mode: "simulated" | "camera") => void;
  onInjectScenario: (patientId: string, scenario: string) => void;
}

const DEFAULT_POSE: PoseContextFrame = {
  activity_state: "rest",
  exercise_type: "none",
  rep_count: 0,
  rep_quality: 92,
  rom_deg: 0,
  movement_speed: 0,
  fall_detected: false,
  fall_confidence: 0,
};

export const LiveCameraPanel: React.FC<LiveCameraPanelProps> = ({
  poseMode,
  contextBlindAvoided,
  onPoseModeChange,
  onInjectScenario,
}) => {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const trackerRef = useRef(new BrowserPoseTracker());
  const exerciseRef = useRef<string>("standing_sky_reach");

  const [selectedExercise, setSelectedExercise] = useState<string>("standing_sky_reach");
  const [livePose, setLivePose] = useState<PoseContextFrame>(DEFAULT_POSE);
  const [cameraStatus, setCameraStatus] = useState<string>("Simulated PoseAdapter active.");
  const [fallbackNotice, setFallbackNotice] = useState<string | null>(null);

  exerciseRef.current = selectedExercise;

  useEffect(() => {
    if (poseMode !== "camera") {
      setCameraStatus("Simulated PoseAdapter active.");
      return;
    }

    let cancelled = false;
    let rafId = 0;
    let stream: MediaStream | null = null;
    let landmarker: Awaited<ReturnType<typeof createPoseLandmarker>> | null = null;
    let lastUploadMs = 0;

    async function startWebcamPose() {
      if (
        typeof navigator === "undefined" ||
        !navigator.mediaDevices ||
        !navigator.mediaDevices.getUserMedia
      ) {
        setFallbackNotice(
          "No webcam API available in this browser context. Automatically falling back to SimulatedPoseAdapter."
        );
        await setPoseMode("simulated").catch(() => undefined);
        onPoseModeChange("simulated");
        return;
      }

      try {
        setCameraStatus("Initializing webcam and local MediaPipe PoseLandmarker...");
        setFallbackNotice(null);
        stream = await navigator.mediaDevices.getUserMedia({
          video: { width: 640, height: 480, facingMode: "user" },
          audio: false,
        });
        if (cancelled) return;

        const video = videoRef.current;
        if (video) {
          video.srcObject = stream;
          await video.play();
        }

        landmarker = await createPoseLandmarker();
        if (cancelled) return;
        trackerRef.current.reset();
        setCameraStatus("Live browser MediaPipe inference running (local only).");

        const loop = () => {
          if (cancelled) return;
          const v = videoRef.current;
          const c = canvasRef.current;
          if (v && c && v.readyState >= 2 && landmarker) {
            if (c.width !== v.videoWidth || c.height !== v.videoHeight) {
              c.width = v.videoWidth || 640;
              c.height = v.videoHeight || 480;
            }
            const nowMs = performance.now();
            const result = landmarker.detectForVideo(v, nowMs);
            const lms = result.landmarks?.[0];
            const frame = trackerRef.current.evaluate(lms, exerciseRef.current, nowMs);
            setLivePose(frame);

            const ctx = c.getContext("2d");
            if (ctx) {
              drawPoseSkeleton(ctx, lms || [], c.width, c.height, frame.activity_state);
            }

            if (nowMs - lastUploadMs >= 900) {
              lastUploadMs = nowMs;
              void pushLivePose(frame, "patient-01").catch(() => undefined);
            }
          }
          rafId = window.requestAnimationFrame(loop);
        };
        rafId = window.requestAnimationFrame(loop);
      } catch (err) {
        const msg = err instanceof Error ? err.message : "Camera initialization failed";
        setFallbackNotice(
          `Webcam / MediaPipe unavailable (${msg}). Automatically reverted to SimulatedPoseAdapter.`
        );
        await setPoseMode("simulated").catch(() => undefined);
        onPoseModeChange("simulated");
      }
    }

    void startWebcamPose();

    return () => {
      cancelled = true;
      if (rafId) window.cancelAnimationFrame(rafId);
      if (stream) {
        stream.getTracks().forEach((t) => t.stop());
      }
      if (landmarker) {
        landmarker.close();
      }
    };
  }, [poseMode, onPoseModeChange]);

  const switchMode = async (mode: "simulated" | "camera") => {
    setFallbackNotice(null);
    await setPoseMode(mode);
    onPoseModeChange(mode);
  };

  return (
    <section className="panel" style={{ margin: "12px 18px 0" }}>
      <div className="panel-header">
        <div>
          <h2>Live Camera Demo Mode (Target Patient: Meera Nair, patient-01)</h2>
          <div style={{ fontSize: 12, color: "#475569", marginTop: 2 }}>
            Privacy: Video stays strictly in browser memory (WASM). Only numeric{" "}
            <code>PoseContextFrame</code> metrics are sent to the backend. Patient vitals remain
            simulated reactively.
          </div>
        </div>

        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <button
            type="button"
            className={`btn ${poseMode === "simulated" ? "btn-primary" : ""}`}
            onClick={() => void switchMode("simulated")}
          >
            <CameraOff size={13} />
            Simulated Pose
          </button>
          <button
            type="button"
            className={`btn ${poseMode === "camera" ? "btn-primary" : ""}`}
            onClick={() => void switchMode("camera")}
          >
            <Camera size={13} />
            Live Webcam MediaPipe
          </button>
        </div>
      </div>

      {fallbackNotice && (
        <div
          style={{
            background: "#fffbeb",
            borderBottom: "1px solid #fde68a",
            color: "#92400e",
            fontSize: 12,
            padding: "8px 14px",
            display: "flex",
            alignItems: "center",
            gap: 8,
          }}
        >
          <AlertTriangle size={14} />
          <span>{fallbackNotice}</span>
        </div>
      )}

      <div className="live-camera-box">
        <div className="video-stage">
          <video ref={videoRef} muted playsInline />
          <canvas ref={canvasRef} />
          {poseMode !== "camera" && (
            <div
              style={{
                position: "absolute",
                inset: 0,
                display: "grid",
                placeItems: "center",
                color: "#cbd5e1",
                fontSize: 12,
                textAlign: "center",
                padding: 16,
              }}
            >
              Webcam paused. Select "Live Webcam MediaPipe" to track real pose kinematics, or run in
              deterministic Simulated mode.
            </div>
          )}
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
            <span className="badge badge-info">{cameraStatus}</span>
            <span className="badge badge-ok num">
              Context-Blind False Alarms Prevented: {contextBlindAvoided}
            </span>
          </div>

          <div className="kpi-grid num" style={{ padding: 0 }}>
            <div className="kpi-box">
              <div className="kpi-label">Detected State</div>
              <div className="kpi-val" style={{ textTransform: "uppercase", fontSize: 16 }}>
                {livePose.activity_state}
              </div>
              <div className="kpi-sub">Speed {livePose.movement_speed}</div>
            </div>
            <div className="kpi-box">
              <div className="kpi-label">Reps / Quality</div>
              <div className="kpi-val" style={{ fontSize: 16 }}>
                {livePose.rep_count} reps
              </div>
              <div className="kpi-sub">Quality {livePose.rep_quality}%</div>
            </div>
            <div className="kpi-box">
              <div className="kpi-label">Active ROM</div>
              <div className="kpi-val" style={{ fontSize: 16 }}>
                {livePose.rom_deg} deg
              </div>
              <div className="kpi-sub">
                Fall conf {(livePose.fall_confidence * 100).toFixed(0)}%
              </div>
            </div>
          </div>

          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
            <select
              aria-label="Live camera rehab exercise"
              className="select-input"
              value={selectedExercise}
              onChange={(e) => setSelectedExercise(e.target.value)}
            >
              {REMOTION_EXERCISES.map((ex) => (
                <option key={ex.id} value={ex.id}>
                  {ex.label}
                </option>
              ))}
            </select>

            <button
              type="button"
              className="btn btn-warn"
              onClick={() => onInjectScenario("patient-01", "resting_tachycardia")}
            >
              <HeartPulse size={13} />
              Inject Resting Tachycardia
            </button>

            <button
              type="button"
              className="btn btn-danger"
              onClick={() => onInjectScenario("patient-01", "fall_event")}
            >
              <ShieldAlert size={13} />
              Simulate Fall
            </button>
          </div>
        </div>
      </div>
    </section>
  );
};
