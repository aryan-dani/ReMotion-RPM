from __future__ import annotations

from datetime import datetime
from typing import Dict, Optional

from shared.schemas import ActivityState, PatientProfile, PoseContextFrame

from .interface import PoseSourceAdapter
from .simulated_adapter import SimulatedPoseAdapter


class LiveMediaPipePoseAdapter(PoseSourceAdapter):
    """
    Receives real numeric PoseContextFrame payloads computed from MediaPipe landmarks
    (either from the browser MediaPipe Tasks Vision worker or external engine),
    automatically falling back to SimulatedPoseAdapter when no fresh frame arrives.
    """

    def __init__(self, fallback_timeout_sec: float = 6.0) -> None:
        self._fallback = SimulatedPoseAdapter()
        self._latest_frames: Dict[str, tuple[datetime, PoseContextFrame]] = {}
        self._timeout = fallback_timeout_sec

    def push_external_frame(self, patient_id: str, frame: PoseContextFrame, ts: datetime) -> None:
        self._latest_frames[patient_id] = (ts, frame)

    def clear_patient(self, patient_id: str) -> None:
        self._latest_frames.pop(patient_id, None)

    def has_fresh_frame(self, patient_id: str, now: datetime) -> bool:
        entry = self._latest_frames.get(patient_id)
        if not entry:
            return False
        age = abs((now - entry[0]).total_seconds())
        return age <= self._timeout

    def get_frame(
        self,
        profile: PatientProfile,
        step: int,
        timestamp: datetime,
        override_state: Optional[ActivityState] = None,
    ) -> PoseContextFrame:
        if override_state == "fall":
            return self._fallback.get_frame(profile, step, timestamp, override_state="fall")
        entry = self._latest_frames.get(profile.patient_id)
        if entry is not None and abs((timestamp - entry[0]).total_seconds()) <= self._timeout:
            return entry[1]
        return self._fallback.get_frame(profile, step, timestamp, override_state=override_state)
