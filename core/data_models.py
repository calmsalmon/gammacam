"""Shared data structures exchanged between pipeline layers.

This module defines immutable and mutable structured data types that
are the only communication contract between the five layers of the
system: video input, object detection, object tracking, event
intelligence, and output.  No layer accesses another layer's internal
implementation; all data passing goes through these models.

Models
------
Detection
    Raw object detection produced by a detector for a single frame.
DetectionResult
    The standardized result returned by any detector for one frame.
TrackedObject
    A track maintained by the object tracker across frames.
VisualEvent
    A structured event emitted by the event intelligence layer.
VideoFrame
    A normalized frame passed between video input and detection.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

__all__ = [
    "BoundingBox",
    "Detection",
    "DetectionResult",
    "TrackedObject",
    "VideoFrame",
    "VisualEvent",
]


def _now() -> float:
    """Return the current monotonic-ish timestamp in seconds.

    Returns:
        float: Seconds since the Unix epoch (``time.time()``).
    """
    return time.time()


def _new_id() -> str:
    """Return a short unique identifier string.

    Returns:
        str: Twelve hex characters derived from ``uuid4``.
    """
    return uuid.uuid4().hex[:12]


@dataclass(frozen=True, slots=True)
class BoundingBox:
    """Axis-aligned bounding box in pixel coordinates.

    Attributes:
        x_min: Left edge of the box in pixels.
        y_min: Top edge of the box in pixels.
        x_max: Right edge of the box in pixels.
        y_max: Bottom edge of the box in pixels.
    """

    x_min: float
    y_min: float
    x_max: float
    y_max: float

    @property
    def center(self) -> tuple[float, float]:
        """Return the center point ``(x, y)`` of the box."""
        return ((self.x_min + self.x_max) / 2.0, (self.y_min + self.y_max) / 2.0)

    @property
    def width(self) -> float:
        """Return the box width in pixels."""
        return self.x_max - self.x_min

    @property
    def height(self) -> float:
        """Return the box height in pixels."""
        return self.y_max - self.y_min

    @property
    def area(self) -> float:
        """Return the box area in square pixels."""
        return self.width * self.height

    def iou(self, other: BoundingBox) -> float:
        """Compute intersection-over-union with another box.

        Args:
            other: The box to compare against.

        Returns:
            float: IoU in the range ``[0.0, 1.0]``.
        """
        inter_x_min = max(self.x_min, other.x_min)
        inter_y_min = max(self.y_min, other.y_min)
        inter_x_max = min(self.x_max, other.x_max)
        inter_y_max = min(self.y_max, other.y_max)
        inter_w = max(0.0, inter_x_max - inter_x_min)
        inter_h = max(0.0, inter_y_max - inter_y_min)
        inter_area = inter_w * inter_h
        union_area = self.area + other.area - inter_area
        if union_area <= 0.0:
            return 0.0
        return inter_area / union_area

    def center_distance(self, other: BoundingBox) -> float:
        """Compute Euclidean distance between box centers.

        Args:
            other: The box to compare against.

        Returns:
            float: Distance in pixels between the two centers.
        """
        cx1, cy1 = self.center
        cx2, cy2 = other.center
        return ((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2) ** 0.5


@dataclass(frozen=True, slots=True)
class Detection:
    """A single object detection produced by a detector.

    Attributes:
        class_id: Integer class index reported by the model.
        class_name: Human-readable class name (``person``, ``car``, ...).
        confidence: Confidence score in ``[0.0, 1.0]``.
        bbox: Bounding box in pixel coordinates.
        frame_id: Identifier of the frame this detection came from.
        track_id: Optional tracker-assigned ID; filled in later by the
            tracking layer.  Detectors always leave this unset.
        source_model: Name of the model that produced this detection,
            e.g. ``"yolo26n"`` or ``"package_detector"``.
    """

    class_id: int
    class_name: str
    confidence: float
    bbox: BoundingBox
    frame_id: int
    track_id: int | None = None
    source_model: str = "yolo26n"

    @property
    def center(self) -> tuple[float, float]:
        """Return the bounding box center."""
        return self.bbox.center


@dataclass(frozen=True, slots=True)
class DetectionResult:
    """Standardized output of a detector for a single frame.

    Attributes:
        frame_id: Identifier of the frame that was processed.
        detections: Detections found in the frame.
        inference_ms: Wall-clock inference time in milliseconds.
        model_name: Name of the detector that produced the result.
        timestamp: Epoch seconds when detection completed.
    """

    frame_id: int
    detections: tuple[Detection, ...] = ()
    inference_ms: float = 0.0
    model_name: str = "yolo26n"
    timestamp: float = field(default_factory=_now)

    @property
    def is_empty(self) -> bool:
        """Return True when no detections were found."""
        return len(self.detections) == 0

    @property
    def count(self) -> int:
        """Return the number of detections."""
        return len(self.detections)

    def with_detections(self, detections: tuple[Detection, ...]) -> DetectionResult:
        """Return a copy carrying a different detection set.

        Args:
            detections: Replacement detections.

        Returns:
            DetectionResult: A shallow copy with the new detections.
        """
        return DetectionResult(
            frame_id=self.frame_id,
            detections=detections,
            inference_ms=self.inference_ms,
            model_name=self.model_name,
            timestamp=self.timestamp,
        )


@dataclass(slots=True)
class TrackedObject:
    """A tracked object maintained across frames by the tracker.

    Attributes:
        track_id: Unique tracker-assigned identifier.
        class_name: Human-readable class name.
        confidence: Most recent detection confidence.
        bbox: Most recent bounding box.
        center: Most recent center point ``(x, y)``.
        first_seen: Timestamp when the track was created.
        last_seen: Timestamp when the track was last matched.
        position_history: Chronological ``(timestamp, center)`` samples.
        is_active: Whether the track is currently being matched.
        frame_count: Number of frames the object has been observed.
        direction: Optional ``(dx, dy)`` movement direction vector.
    """

    track_id: int
    class_name: str
    confidence: float
    bbox: BoundingBox
    center: tuple[float, float]
    first_seen: float
    last_seen: float
    position_history: list[tuple[float, tuple[float, float]]] = field(
        default_factory=list
    )
    is_active: bool = True
    frame_count: int = 1
    direction: tuple[float, float] | None = None

    @property
    def age_seconds(self) -> float:
        """Return how long (in seconds) the object has been tracked."""
        return self.last_seen - self.first_seen

    @property
    def time_since_seen(self) -> float:
        """Return seconds since the object was last seen."""
        return _now() - self.last_seen

    @property
    def is_visible(self) -> bool:
        """Return True when the object was matched in the latest update."""
        return self.is_active

    def update(
        self,
        bbox: BoundingBox,
        confidence: float,
        timestamp: float | None = None,
    ) -> None:
        """Update the track with a new observation.

        Args:
            bbox: New bounding box.
            confidence: New confidence score.
            timestamp: Observation time; defaults to now.
        """
        observed_at = timestamp if timestamp is not None else _now()
        previous_center = self.center
        self.bbox = bbox
        self.center = bbox.center
        self.confidence = confidence
        self.last_seen = observed_at
        self.is_active = True
        self.frame_count += 1
        self.direction = (
            self.center[0] - previous_center[0],
            self.center[1] - previous_center[1],
        )
        self.position_history.append((observed_at, self.center))

    def mark_invisible(self) -> None:
        """Mark the track as not currently visible (occluded or gone)."""
        self.is_active = False


@dataclass(frozen=True, slots=True)
class VisualEvent:
    """A structured event emitted by the event intelligence layer.

    Attributes:
        event_type: Machine-readable event type, e.g.
            ``"package_delivery"`` or ``"potential_package_theft"``.
        confidence: Event confidence in ``[0.0, 1.0]``.
        description: Human-readable explanation for console output.
        involved_track_ids: Track IDs involved in the event.
        metadata: Additional structured observations.
        event_id: Unique identifier for this event instance.
        timestamp: Epoch seconds when the event was generated.
    """

    event_type: str
    confidence: float
    description: str
    involved_track_ids: tuple[int, ...] = ()
    metadata: dict[str, object] = field(default_factory=dict)
    event_id: str = field(default_factory=_new_id)
    timestamp: float = field(default_factory=_now)


@dataclass(frozen=True, slots=True)
class VideoFrame:
    """A normalized video frame passed through the pipeline.

    Attributes:
        frame_id: Monotonically increasing frame identifier.
        image: The frame image as a NumPy array ``(H, W, C)``.
        timestamp: Epoch seconds when the frame was captured.
        source_name: Name of the source that produced the frame.
        width: Frame width in pixels.
        height: Frame height in pixels.
    """

    frame_id: int
    image: object
    timestamp: float = field(default_factory=_now)
    source_name: str = "file"
    width: int = 0
    height: int = 0

    @property
    def is_valid(self) -> bool:
        """Return True when the image payload looks usable."""
        if self.image is None:
            return False
        try:
            shape = getattr(self.image, "shape", None)
        except AttributeError:
            return False
        if shape is None or len(shape) < 2:
            return False
        return shape[0] > 0 and shape[1] > 0
