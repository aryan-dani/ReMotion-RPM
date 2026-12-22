from __future__ import annotations

import math
from datetime import datetime
from typing import Optional

from shared.schemas import ActivityState, PatientProfile, PoseContextFrame

from .interface import PoseSourceAdapter


class SimulatedPoseAdapter(PoseSourceAdapter):
    """Generates deterministic activity and ReMotion rehab kinematics aligned to a daily schedule."""

    def __init__(self) -> None:
        self._rep_counters: dict[str, int] = {}

    def reset(self) -> None:
        self._rep_counters.clear()

    def get_frame(
        self,
        profile: PatientProfile,
        step: int,
        timestamp: datetime,
        override_state: Optional[ActivityState] = None,
    ) -> PoseContextFrame:
        cycle_pos = step % 120
        if override_state is not None:
            state = override_state
        elif 24 <= cycle_pos < 44:
            state = "walking"
        elif 52 <= cycle_pos < 78:
            state = "exercise"
        elif 78 <= cycle_pos < 90:
            state = "recovery"
        else:
            state = "rest"

        reps = self._rep_counters.get(profile.patient_id, 0)
        if state == "exercise":
            if step % 2 == 0:
                reps += 1
                self._rep_counters[profile.patient_id] = reps
            rom = profile.target_rom_deg + 2.5 * math.sin(step * 0.45)
            return PoseContextFrame(
                activity_state="exercise",
                exercise_type=profile.primary_exercise,
                rep_count=reps,
                rep_quality=round(91.0 + 4.5 * math.cos(step * 0.3), 1),
                rom_deg=round(max(20.0, rom), 1),
                movement_speed=round(0.24 + 0.04 * math.sin(step * 0.5), 3),
                fall_detected=False,
                fall_confidence=0.0,
            )

        if state == "walking":
            return PoseContextFrame(
                activity_state="walking",
                exercise_type="ambulation",
                rep_count=reps,
                rep_quality=94.0,
                rom_deg=round(max(15.0, profile.target_rom_deg * 0.55), 1),
                movement_speed=round(0.85 + 0.1 * math.sin(step * 0.35), 3),
                fall_detected=False,
                fall_confidence=0.0,
            )

        if state == "recovery":
            return PoseContextFrame(
                activity_state="recovery",
                exercise_type="cooldown",
                rep_count=reps,
                rep_quality=95.0,
                rom_deg=12.0,
                movement_speed=0.05,
                fall_detected=False,
                fall_confidence=0.0,
            )

        if state == "fall":
            return PoseContextFrame(
                activity_state="fall",
                exercise_type=profile.primary_exercise,
                rep_count=reps,
                rep_quality=25.0,
                rom_deg=18.0,
                movement_speed=1.72,
                fall_detected=True,
                fall_confidence=0.93,
            )

        return PoseContextFrame(
            activity_state="rest",
            exercise_type="none",
            rep_count=reps,
            rep_quality=100.0,
            rom_deg=0.0,
            movement_speed=0.02,
            fall_detected=False,
            fall_confidence=0.0,
        )
