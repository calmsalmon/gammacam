"""Console reporter for Layer 5 (Output and Integration).

Prints detections and events to the terminal.  This is the only
output implementation required for now; the
:class:`~interfaces.reporter_interface.Reporter` interface makes it
trivial to add database, API, websocket, or notification sinks later
without touching detection or event logic.
"""

from __future__ import annotations

import time

from core.data_models import VisualEvent
from interfaces.reporter_interface import Reporter

__all__ = ["ConsoleReporter"]


def _category_label(class_name: str) -> str:
    """Map a model class name to a report category label.

    Args:
        class_name: Model class name, e.g. ``"person"``.

    Returns:
        str: ``"Person"``, ``"Vehicle"``, ``"Package"``, or the
            capitalized class name.
    """
    lowered = class_name.lower()
    if lowered in {"person"}:
        return "Person"
    if lowered in {
        "car", "truck", "bus", "train", "motorcycle", "bicycle",
        "boat", "airplane",
    }:
        return "Vehicle"
    if lowered in {"box", "package", "parcel", "suitcase", "backpack", "handbag"}:
        return "Package"
    return class_name.capitalize()


class ConsoleReporter(Reporter):
    """Reporter that prints events and detections to stdout."""

    def report(self, event: VisualEvent) -> None:
        """Print a visual event.

        Args:
            event: Event to output.
        """
        track_info = ""
        if event.involved_track_ids:
            ids = ", ".join(str(t) for t in event.involved_track_ids)
            track_info = f" | Tracks: {ids}"
        stamp = time.strftime("%H:%M:%S", time.localtime(event.timestamp))
        print(
            f"[EVENT] {event.description} "
            f"(type={event.event_type}, confidence={event.confidence:.2f}, "
            f"time={stamp}{track_info})"
        )

    def report_detection(
        self, class_name: str, track_id: int | None, confidence: float
    ) -> None:
        """Print a single object detection.

        Args:
            class_name: Detected class name.
            track_id: Tracker-assigned ID, if any.
            confidence: Detection confidence score.
        """
        label = _category_label(class_name)
        track_text = f"Track ID: {track_id}" if track_id is not None else "Track ID: -"
        print(f"[DETECTION] {label} detected | {track_text} | conf={confidence:.2f}")
