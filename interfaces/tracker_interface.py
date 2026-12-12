"""Object tracker interface for Layer 3 (Object Tracking).

The tracker associates detections across frames and maintains object
history.  It knows nothing about events or theft rules.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from core.data_models import DetectionResult, TrackedObject

__all__ = ["ObjectTracker"]


class ObjectTracker(ABC):
    """Common interface for all object trackers."""

    @abstractmethod
    def update(
        self, detections: DetectionResult, timestamp: float | None = None
    ) -> list[TrackedObject]:
        """Associate detections with existing tracks.

        Args:
            detections: Detections for the current frame.
            timestamp: Observation time; defaults to the result time.

        Returns:
            list[TrackedObject]: Tracks updated in this frame.
        """

    @abstractmethod
    def get_active_tracks(self) -> list[TrackedObject]:
        """Return tracks matched recently (still considered alive)."""

    @abstractmethod
    def get_track(self, track_id: int) -> TrackedObject | None:
        """Return a track by ID, or ``None`` if unknown/expired."""

    @abstractmethod
    def expire_old_tracks(self, now: float | None = None) -> int:
        """Remove tracks unseen for too long.

        Args:
            now: Current time; defaults to the result-based clock.

        Returns:
            int: Number of tracks removed.
        """
