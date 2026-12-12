"""Centralized configuration and runtime detection/event controls.

This module owns every configurable value in the system: model paths,
confidence thresholds, tracking parameters, video settings, enabled
detection categories, and enabled event types.  Configuration is kept
separate from detection and event logic so the larger application (or a
future GUI) can change settings at runtime without restarting the
pipeline.

Public API
----------
RuntimeConfig
    Thread-safe configuration holder.  Provides
    ``set_detection_enabled``, ``set_event_enabled``,
    ``get_detection_settings``, ``get_event_settings``,
    ``enable_all_detections``, ``disable_all_detections``,
    ``enable_all_events``, and ``disable_all_events``.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "DEFAULT_DETECTION_CONFIG",
    "DEFAULT_EVENT_CONFIG",
    "RuntimeConfig",
    "UnknownCategoryError",
    "UnknownEventError",
]


class UnknownCategoryError(ValueError):
    """Raised when an unsupported detection category is requested."""


class UnknownEventError(ValueError):
    """Raised when an unsupported event type is requested."""


# Default detection category toggles.  Keys are the public category
# names accepted by RuntimeConfig.set_detection_enabled().  The
# "vehicles" umbrella toggle covers car/truck/motorcycle/bicycle
# unless a more specific toggle says otherwise.
DEFAULT_DETECTION_CONFIG: dict[str, bool] = {
    "people": True,
    "vehicles": True,
    "cars": True,
    "trucks": True,
    "motorcycles": True,
    "bicycles": False,
    "packages": True,
    "cardboard_boxes": True,
}

# Default event type toggles.  Keys are the public event names
# accepted by RuntimeConfig.set_event_enabled().
DEFAULT_EVENT_CONFIG: dict[str, bool] = {
    "package_delivery": True,
    "package_pickup": True,
    "potential_package_theft": True,
    "unattended_package": True,
    "person_entry_exit": True,
    "vehicle_entry_exit": True,
    "suspicious_interaction": True,
}

# Mapping from COCO-style class names produced by YOLO models to the
# public detection categories above.  Detection filtering uses this
# table so a disabled category never reaches tracking or events.
CLASS_TO_CATEGORY: dict[str, str] = {
    "person": "people",
    "car": "cars",
    "truck": "trucks",
    "motorcycle": "motorcycles",
    "bicycle": "bicycles",
    "bus": "vehicles",
    "train": "vehicles",
    "boat": "vehicles",
    "airplane": "vehicles",
    "box": "cardboard_boxes",
    "package": "packages",
    "parcel": "packages",
    "suitcase": "packages",
    "backpack": "packages",
    "handbag": "cardboard_boxes",
}

# Categories considered "package-like" for the package monitor.
PACKAGE_CLASSES: frozenset[str] = frozenset(
    {"box", "package", "parcel", "suitcase", "backpack", "handbag"}
)
PACKAGE_CATEGORIES: frozenset[str] = frozenset({"packages", "cardboard_boxes"})

# Categories considered vehicles for vehicle entry/exit events.
VEHICLE_CLASSES: frozenset[str] = frozenset(
    {"car", "truck", "bus", "train", "motorcycle", "bicycle", "boat", "airplane"}
)

PEOPLE_CLASSES: frozenset[str] = frozenset({"person"})


@dataclass
class ModelSettings:
    """Paths and inference settings for detection models.

    Attributes:
        yolo_model_path: Path to the primary YOLO26n weights file.
        package_model_path: Optional path to a custom-trained package
            detector.  ``None`` disables the package model.
        confidence_threshold: Minimum confidence for a detection to be
            reported (primary model).
        package_confidence_threshold: Minimum confidence for the
            package model.
        device: Inference device: ``"cpu"``, ``"cuda"``, or ``"auto"``.
        image_size: Model input image size in pixels.
    """

    yolo_model_path: Path = field(default_factory=lambda: Path("models/yolo26n.pt"))
    package_model_path: Path | None = None
    confidence_threshold: float = 0.35
    package_confidence_threshold: float = 0.40
    device: str = "auto"
    image_size: int = 640


@dataclass
class TrackingSettings:
    """Parameters for the ByteTrack-style tracker.

    Attributes:
        iou_threshold: Minimum IoU for associating a detection with a
            track.
        max_age_seconds: Seconds a track is kept after its last
            observation before expiring.
        min_hits: Minimum observations before a track is reported.
        max_history: Maximum position samples retained per track.
    """

    iou_threshold: float = 0.3
    max_age_seconds: float = 5.0
    min_hits: int = 2
    max_history: int = 300


@dataclass
class VideoSettings:
    """Parameters for video input and frame processing.

    Attributes:
        source_path: Path to a prerecorded video file, or ``None`` when
            frames are submitted externally via ``LiveFrameSource``.
        frame_interval: Process one frame out of every N frames.
        processing_width: Maximum processing width in pixels (0 = keep).
        processing_height: Maximum processing height in pixels (0 = keep).
        queue_max_size: Maximum frames buffered in the live queue.
        queue_overflow: Behavior when the live queue is full:
            ``"drop_oldest"`` or ``"drop_newest"``.
    """

    source_path: Path | None = None
    frame_interval: int = 1
    processing_width: int = 0
    processing_height: int = 0
    queue_max_size: int = 30
    queue_overflow: str = "drop_oldest"


@dataclass
class EventSettings:
    """Thresholds and timing used by the event intelligence layer.

    Attributes:
        proximity_distance_px: Center distance (pixels) at which a
            person is considered "near" a package.
        pickup_movement_px: Package movement (pixels) that suggests a
            pickup when combined with a nearby person.
        unattended_seconds: Seconds a package may sit unattended
            before an ``unattended_package`` event fires.
        disappearance_grace_seconds: Seconds a package may be missing
            before it counts as removed rather than occluded.
        duplicate_suppression_seconds: Minimum seconds between two
            identical events of the same type for the same tracks.
        theft_confidence: Confidence assigned to a
            ``potential_package_theft`` event.
    """

    proximity_distance_px: float = 120.0
    pickup_movement_px: float = 25.0
    unattended_seconds: float = 60.0
    disappearance_grace_seconds: float = 3.0
    duplicate_suppression_seconds: float = 10.0
    theft_confidence: float = 0.55


class RuntimeConfig:
    """Thread-safe runtime configuration with detection/event toggles.

    All detection and event toggles can be changed at runtime from any
    thread; the pipeline reads them through the ``is_detection_enabled``
    / ``is_event_enabled`` helpers on every frame, so changes take
    effect immediately without restarting.

    Args:
        detection_config: Optional override for
            ``DEFAULT_DETECTION_CONFIG``.
        event_config: Optional override for ``DEFAULT_EVENT_CONFIG``.
        models: Model settings.
        tracking: Tracking settings.
        video: Video settings.
        events: Event intelligence thresholds.
    """

    def __init__(
        self,
        detection_config: dict[str, bool] | None = None,
        event_config: dict[str, bool] | None = None,
        models: ModelSettings | None = None,
        tracking: TrackingSettings | None = None,
        video: VideoSettings | None = None,
        events: EventSettings | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._detection_config: dict[str, bool] = dict(
            DEFAULT_DETECTION_CONFIG
        )
        if detection_config is not None:
            self._validate_keys(
                detection_config, DEFAULT_DETECTION_CONFIG, UnknownCategoryError
            )
            self._detection_config.update(detection_config)
        self._event_config: dict[str, bool] = dict(DEFAULT_EVENT_CONFIG)
        if event_config is not None:
            self._validate_keys(
                event_config, DEFAULT_EVENT_CONFIG, UnknownEventError
            )
            self._event_config.update(event_config)
        self.models = models if models is not None else ModelSettings()
        self.tracking = tracking if tracking is not None else TrackingSettings()
        self.video = video if video is not None else VideoSettings()
        self.events = events if events is not None else EventSettings()

    @staticmethod
    def _validate_keys(
        values: dict[str, bool],
        allowed: dict[str, bool],
        error_type: type[ValueError],
    ) -> None:
        """Reject unknown keys in a settings override mapping.

        Args:
            values: Mapping supplied by the caller.
            allowed: Mapping containing the supported keys.
            error_type: Exception class to raise for unknown keys.

        Raises:
            ValueError: If any key in ``values`` is not supported.
        """
        unknown = sorted(set(values) - set(allowed))
        if unknown:
            raise error_type(
                f"Unsupported setting(s): {', '.join(unknown)}. "
                f"Supported: {', '.join(sorted(allowed))}"
            )

    # -- Detection toggles -------------------------------------------------

    def set_detection_enabled(self, category: str, enabled: bool) -> None:
        """Enable or disable a detection category at runtime.

        Args:
            category: One of the keys in ``DEFAULT_DETECTION_CONFIG``.
            enabled: New state for the category.

        Raises:
            UnknownCategoryError: If ``category`` is not supported.
        """
        with self._lock:
            if category not in self._detection_config:
                supported = ", ".join(sorted(self._detection_config))
                raise UnknownCategoryError(
                    f"Unknown detection category {category!r}. "
                    f"Supported categories: {supported}"
                )
            self._detection_config[category] = bool(enabled)
        state = "enabled" if enabled else "disabled"
        print(f"[CONFIG] Detection category '{category}' {state}")

    def is_detection_enabled(self, category: str) -> bool:
        """Return whether a detection category is currently enabled.

        Args:
            category: Detection category name.

        Returns:
            bool: Current state; unknown categories return ``False``.
        """
        with self._lock:
            return self._detection_config.get(category, False)

    def get_detection_settings(self) -> dict[str, bool]:
        """Return a snapshot copy of all detection settings."""
        with self._lock:
            return dict(self._detection_config)

    def enable_all_detections(self) -> None:
        """Enable every detection category without losing the ability
        to re-disable individual categories afterwards."""
        with self._lock:
            for key in self._detection_config:
                self._detection_config[key] = True
        print("[CONFIG] All detection categories enabled")

    def disable_all_detections(self) -> None:
        """Disable every detection category."""
        with self._lock:
            for key in self._detection_config:
                self._detection_config[key] = False
        print("[CONFIG] All detection categories disabled")

    def is_class_enabled(self, class_name: str) -> bool:
        """Return whether a model class name passes detection toggles.

        A class is enabled when its specific category is enabled and,
        for vehicle classes, the ``vehicles`` umbrella is also enabled.
        Classes with no known category mapping are treated as enabled
        so custom package models keep working unless the ``packages``
        category is disabled and the class is package-like.

        Args:
            class_name: Model class name, e.g. ``"person"``.

        Returns:
            bool: Whether detections of this class should pass.
        """
        category = CLASS_TO_CATEGORY.get(class_name.lower())
        with self._lock:
            if category is None:
                if class_name.lower() in PACKAGE_CLASSES:
                    return self._detection_config.get("packages", True)
                return True
            if not self._detection_config.get(category, False):
                return False
            if category in {"cars", "trucks", "motorcycles", "bicycles"}:
                return self._detection_config.get("vehicles", True)
            return True

    # -- Event toggles -----------------------------------------------------

    def set_event_enabled(self, event_type: str, enabled: bool) -> None:
        """Enable or disable an event type at runtime.

        Args:
            event_type: One of the keys in ``DEFAULT_EVENT_CONFIG``.
            enabled: New state for the event type.

        Raises:
            UnknownEventError: If ``event_type`` is not supported.
        """
        with self._lock:
            if event_type not in self._event_config:
                supported = ", ".join(sorted(self._event_config))
                raise UnknownEventError(
                    f"Unknown event type {event_type!r}. "
                    f"Supported event types: {supported}"
                )
            self._event_config[event_type] = bool(enabled)
        state = "enabled" if enabled else "disabled"
        print(f"[CONFIG] Event type '{event_type}' {state}")

    def is_event_enabled(self, event_type: str) -> bool:
        """Return whether an event type is currently enabled.

        Args:
            event_type: Event type name.

        Returns:
            bool: Current state; unknown types return ``False``.
        """
        with self._lock:
            return self._event_config.get(event_type, False)

    def get_event_settings(self) -> dict[str, bool]:
        """Return a snapshot copy of all event settings."""
        with self._lock:
            return dict(self._event_config)

    def enable_all_events(self) -> None:
        """Enable every event type."""
        with self._lock:
            for key in self._event_config:
                self._event_config[key] = True
        print("[CONFIG] All event types enabled")

    def disable_all_events(self) -> None:
        """Disable every event type."""
        with self._lock:
            for key in self._event_config:
                self._event_config[key] = False
        print("[CONFIG] All event types disabled")

    # -- Introspection -----------------------------------------------------

    def describe(self) -> str:
        """Return a human-readable summary of the active configuration."""
        with self._lock:
            detections = ", ".join(
                f"{k}={'ON' if v else 'OFF'}"
                for k, v in sorted(self._detection_config.items())
            )
            events = ", ".join(
                f"{k}={'ON' if v else 'OFF'}"
                for k, v in sorted(self._event_config.items())
            )
        return (
            f"detections: {detections}\n"
            f"events: {events}\n"
            f"model: {self.models.yolo_model_path}\n"
            f"package_model: {self.models.package_model_path}\n"
            f"confidence: {self.models.confidence_threshold}\n"
            f"device: {self.models.device}"
        )
