"""Reporter interface for Layer 5 (Output and Integration).

The reporter is the single output boundary of the system.  Swapping
console output for a database, API, websocket, or notification sink
later requires only a new implementation of this interface.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from core.data_models import VisualEvent

__all__ = ["Reporter"]


class Reporter(ABC):
    """Common interface for all event/detection reporters."""

    @abstractmethod
    def report(self, event: VisualEvent) -> None:
        """Report a single visual event.

        Args:
            event: The event to output.
        """

    def report_detection(
        self, class_name: str, track_id: int | None, confidence: float
    ) -> None:
        """Report a single object detection (default: no-op).

        Args:
            class_name: Detected class name.
            track_id: Tracker-assigned ID, if any.
            confidence: Detection confidence score.
        """
