from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Optional

from shared.schemas import ActivityState, PatientProfile, PoseContextFrame


class PoseSourceAdapter(ABC):
    """
    Adapter contract separating vital-sign monitoring from the underlying pose
    capture source. Implementations include deterministic synthetic routines
    and browser/local MediaPipe Tasks pose streams.
    """

    @abstractmethod
    def get_frame(
        self,
        profile: PatientProfile,
        step: int,
        timestamp: datetime,
        override_state: Optional[ActivityState] = None,
    ) -> PoseContextFrame:
        """Produce a validated PoseContextFrame for the given patient and tick."""
