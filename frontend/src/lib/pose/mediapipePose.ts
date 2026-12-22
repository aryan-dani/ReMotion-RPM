import { FilesetResolver, PoseLandmarker, type NormalizedLandmark } from "@mediapipe/tasks-vision";
import type { ActivityState, PoseContextFrame } from "../../types";

export interface ExerciseSpec {
  id: string;
  label: string;
  leftTriplet: [number, number, number];
  rightTriplet: [number, number, number];
  idealMin: number;
  idealMax: number;
  activeThreshold: number;
  exitThreshold: number;
  mode: "high" | "low";
}

export const REMOTION_EXERCISES: ExerciseSpec[] = [
  {
    id: "standing_sky_reach",
    label: "Standing / Seated Sky Reach (Webcam Friendly)",
    leftTriplet: [23, 11, 13],
    rightTriplet: [24, 12, 14],
    idealMin: 150,
    idealMax: 180,
    activeThreshold: 120,
    exitThreshold: 80,
    mode: "high",
  },
  {
    id: "seated_knee_extension",
    label: "Seated Knee Extension",
    leftTriplet: [23, 25, 27],
    rightTriplet: [24, 26, 28],
    idealMin: 160,
    idealMax: 180,
    activeThreshold: 145,
    exitThreshold: 110,
    mode: "high",
  },
  {
    id: "sit_to_stand",
    label: "Sit to Stand",
    leftTriplet: [23, 25, 27],
    rightTriplet: [24, 26, 28],
    idealMin: 70,
    idealMax: 110,
    activeThreshold: 125,
    exitThreshold: 155,
    mode: "low",
  },
  {
    id: "supported_squat",
    label: "Supported Squat",
    leftTriplet: [23, 25, 27],
    rightTriplet: [24, 26, 28],
    idealMin: 70,
    idealMax: 105,
    activeThreshold: 125,
    exitThreshold: 155,
    mode: "low",
  },
  {
    id: "standing_marching",
    label: "Standing Marching",
    leftTriplet: [23, 25, 27],
    rightTriplet: [24, 26, 28],
    idealMin: 60,
    idealMax: 115,
    activeThreshold: 120,
    exitThreshold: 155,
    mode: "low",
  },
];

const SKELETON_EDGES: Array<[number, number]> = [
  [11, 12],
  [11, 13],
  [13, 15],
  [12, 14],
  [14, 16],
  [11, 23],
  [12, 24],
  [23, 24],
  [23, 25],
  [25, 27],
  [24, 26],
  [26, 28],
];

const MODEL_URLS = [
  "/mediapipe/pose_landmarker_lite.task",
  "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker/float16/1/pose_landmarker_lite.task",
];

function calculateAngle(
  a: NormalizedLandmark,
  b: NormalizedLandmark,
  c: NormalizedLandmark
): number | null {
  const bax = a.x - b.x;
  const bay = a.y - b.y;
  const bcx = c.x - b.x;
  const bcy = c.y - b.y;
  const normA = Math.hypot(bax, bay);
  const normC = Math.hypot(bcx, bcy);
  if (normA < 0.015 || normC < 0.015) return null;
  const cos = Math.max(-1, Math.min(1, (bax * bcx + bay * bcy) / (normA * normC)));
  return (Math.acos(cos) * 180) / Math.PI;
}

export async function createPoseLandmarker(): Promise<PoseLandmarker> {
  let vision;
  try {
    vision = await FilesetResolver.forVisionTasks("/mediapipe/wasm");
  } catch {
    vision = await FilesetResolver.forVisionTasks(
      "https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.18/wasm"
    );
  }

  const probe = typeof document !== "undefined" ? document.createElement("canvas") : null;
  const delegates: Array<"GPU" | "CPU"> =
    probe && probe.getContext("webgl2") ? ["GPU", "CPU"] : ["CPU"];

  let lastErr: unknown = null;
  for (const url of MODEL_URLS) {
    for (const delegate of delegates) {
      try {
        return await PoseLandmarker.createFromOptions(vision, {
          baseOptions: {
            modelAssetPath: url,
            delegate,
          },
          runningMode: "VIDEO",
          numPoses: 1,
        });
      } catch (err) {
        lastErr = err;
      }
    }
  }
  throw lastErr instanceof Error ? lastErr : new Error("Failed to load MediaPipe PoseLandmarker");
}

export function drawPoseSkeleton(
  ctx: CanvasRenderingContext2D,
  landmarks: NormalizedLandmark[],
  width: number,
  height: number,
  activityState: ActivityState
): void {
  ctx.clearRect(0, 0, width, height);
  if (!landmarks || landmarks.length === 0) return;

  const strokeColor =
    activityState === "fall"
      ? "#ef4444"
      : activityState === "exercise"
      ? "#10b981"
      : activityState === "walking"
      ? "#38bdf8"
      : "#94a3b8";

  ctx.lineWidth = 3;
  ctx.strokeStyle = strokeColor;
  for (const [i, j] of SKELETON_EDGES) {
    const p1 = landmarks[i];
    const p2 = landmarks[j];
    if (!p1 || !p2) continue;
    if ((p1.visibility ?? 1) < 0.4 || (p2.visibility ?? 1) < 0.4) continue;
    ctx.beginPath();
    ctx.moveTo(p1.x * width, p1.y * height);
    ctx.lineTo(p2.x * width, p2.y * height);
    ctx.stroke();
  }

  for (let idx = 11; idx <= 28; idx++) {
    const pt = landmarks[idx];
    if (!pt || (pt.visibility ?? 1) < 0.4) continue;
    ctx.beginPath();
    ctx.arc(pt.x * width, pt.y * height, 4.5, 0, Math.PI * 2);
    ctx.fillStyle = "#ffffff";
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = strokeColor;
    ctx.stroke();
  }
}

export class BrowserPoseTracker {
  private repCount = 0;
  private inRepZone = false;
  private lastRepAtMs = 0;
  private lastExerciseAtMs = 0;
  private prevJoints: Array<{ x: number; y: number }> | null = null;
  private prevTsMs = 0;
  private smoothedSpeed = 0;
  private latestRom = 0;
  private smoothedQuality = 90;

  public reset(): void {
    this.repCount = 0;
    this.inRepZone = false;
    this.lastRepAtMs = 0;
    this.lastExerciseAtMs = 0;
    this.prevJoints = null;
    this.prevTsMs = 0;
    this.smoothedSpeed = 0;
    this.latestRom = 0;
    this.smoothedQuality = 90;
  }

  public evaluate(
    landmarks: NormalizedLandmark[] | undefined,
    exerciseId: string,
    nowMs: number
  ): PoseContextFrame {
    const spec =
      REMOTION_EXERCISES.find((e) => e.id === exerciseId) || REMOTION_EXERCISES[0];

    if (!landmarks || landmarks.length < 29) {
      return {
        activity_state: "rest",
        exercise_type: spec.id,
        rep_count: this.repCount,
        rep_quality: Number(this.smoothedQuality.toFixed(1)),
        rom_deg: 0,
        movement_speed: 0,
        fall_detected: false,
        fall_confidence: 0,
      };
    }

    // Track RMS velocity over visible upper+core landmarks (shoulders, elbows, wrists, hips)
    const trackIndices = [11, 12, 13, 14, 15, 16, 23, 24];
    const currJoints = trackIndices.map((idx) => ({
      x: landmarks[idx].x,
      y: landmarks[idx].y,
    }));

    if (this.prevJoints && this.prevTsMs > 0) {
      const dtSec = Math.max(0.03, (nowMs - this.prevTsMs) / 1000);
      let sumSq = 0;
      let count = 0;
      for (let i = 0; i < currJoints.length; i++) {
        const lm = landmarks[trackIndices[i]];
        if ((lm.visibility ?? 1) < 0.45) continue;
        const dx = currJoints[i].x - this.prevJoints[i].x;
        const dy = currJoints[i].y - this.prevJoints[i].y;
        sumSq += dx * dx + dy * dy;
        count++;
      }
      const instSpeed = count > 0 ? Math.sqrt(sumSq / count) / dtSec : 0;
      this.smoothedSpeed = 0.72 * this.smoothedSpeed + 0.28 * Math.min(2.0, instSpeed);
    }
    this.prevJoints = currJoints;
    this.prevTsMs = nowMs;

    // Evaluate primary bilateral joint angle; fall back to upper-body shoulder angle if knees off-camera
    const tryTriplet = (t: [number, number, number]): number | null => {
      const a = landmarks[t[0]];
      const b = landmarks[t[1]];
      const c = landmarks[t[2]];
      if (!a || !b || !c) return null;
      if ((a.visibility ?? 1) < 0.45 || (b.visibility ?? 1) < 0.45 || (c.visibility ?? 1) < 0.45) {
        return null;
      }
      return calculateAngle(a, b, c);
    };

    let leftAng = tryTriplet(spec.leftTriplet);
    let rightAng = tryTriplet(spec.rightTriplet);
    let usingUpperFallback = false;

    if (leftAng === null && rightAng === null) {
      // Laptop seated webcam fallback: measure elbow/shoulder reach
      leftAng = tryTriplet([23, 11, 13]) ?? tryTriplet([11, 13, 15]);
      rightAng = tryTriplet([24, 12, 14]) ?? tryTriplet([12, 14, 16]);
      usingUpperFallback = true;
    }

    const candidates = [leftAng, rightAng].filter((x): x is number => x !== null);
    const activeAngle = candidates.length > 0 ? Math.max(...candidates) : 0;
    const minAngle = candidates.length > 0 ? Math.min(...candidates) : 180;
    const measuredRom =
      spec.mode === "high" || usingUpperFallback ? activeAngle : Math.max(0, 180 - minAngle);

    if (measuredRom > 10) {
      this.latestRom = Number((0.6 * this.latestRom + 0.4 * measuredRom).toFixed(1));
    }

    // Hysteresis rep detection
    if (candidates.length > 0) {
      const enteredZone =
        spec.mode === "high" || usingUpperFallback
          ? activeAngle >= spec.activeThreshold
          : minAngle <= spec.activeThreshold;
      const exitedZone =
        spec.mode === "high" || usingUpperFallback
          ? activeAngle <= spec.exitThreshold
          : minAngle >= spec.exitThreshold;

      if (enteredZone && !this.inRepZone) {
        this.inRepZone = true;
        this.lastExerciseAtMs = nowMs;
      } else if (exitedZone && this.inRepZone) {
        this.inRepZone = false;
        if (nowMs - this.lastRepAtMs > 450) {
          this.repCount += 1;
          this.lastRepAtMs = nowMs;
        }
        const qualitySample =
          this.latestRom >= spec.idealMin - 15
            ? 94
            : Math.max(55, 94 - (spec.idealMin - this.latestRom));
        this.smoothedQuality = 0.7 * this.smoothedQuality + 0.3 * qualitySample;
      }
    }

    // Simple fall heuristic: nose/shoulders near lower edge OR severe horizontal torso tilt
    const nose = landmarks[0];
    const ls = landmarks[11];
    const rs = landmarks[12];
    const lh = landmarks[23];
    const rh = landmarks[24];
    let fallDetected = false;
    let fallConfidence = 0.05;
    if (
      ls &&
      rs &&
      lh &&
      rh &&
      (ls.visibility ?? 0) > 0.5 &&
      (lh.visibility ?? 0) > 0.5
    ) {
      const shoulderMidY = (ls.y + rs.y) / 2;
      const hipMidY = (lh.y + rh.y) / 2;
      const torsoVerticalDelta = Math.abs(hipMidY - shoulderMidY);
      const torsoWidth = Math.abs(ls.x - rs.x);
      if (torsoVerticalDelta < torsoWidth * 0.45 && (nose?.y ?? 0) > 0.68) {
        fallDetected = true;
        fallConfidence = 0.88;
      }
    }

    if (this.smoothedSpeed > 0.085 || this.inRepZone || nowMs - this.lastRepAtMs < 2200) {
      this.lastExerciseAtMs = nowMs;
    }

    let activityState: ActivityState = "rest";
    if (fallDetected) {
      activityState = "fall";
    } else if (nowMs - this.lastExerciseAtMs < 2500) {
      activityState = "exercise";
    } else if (this.smoothedSpeed >= 0.045) {
      activityState = "walking";
    } else if (this.lastExerciseAtMs > 0 && nowMs - this.lastExerciseAtMs < 7000) {
      activityState = "recovery";
    }

    return {
      activity_state: activityState,
      exercise_type: activityState === "exercise" ? spec.id : "none",
      rep_count: this.repCount,
      rep_quality: Number(this.smoothedQuality.toFixed(1)),
      rom_deg: Number(Math.min(180, Math.max(0, this.latestRom)).toFixed(1)),
      movement_speed: Number(this.smoothedSpeed.toFixed(3)),
      fall_detected: fallDetected,
      fall_confidence: Number(fallConfidence.toFixed(2)),
    };
  }
}
