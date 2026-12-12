"""EventDetectionService adapter (local AI only).

Detection runs through the existing local pipeline
(``core.VisionPipeline`` + ``detection``/``events`` layers, YOLO
model files loaded from disk, no cloud inference, no paid APIs).
This adapter probes for it honestly:

- If the ``detection``/``core``/``events`` packages and a local
  model file are present, frames from every live stream are fed to
  the pipeline (wrapped as ``VideoFrame`` via ``LiveFrameSource``)
  and real events are recorded through the storage adapter.
- Otherwise detection reports **unavailable** with the exact reason
  (never claims detection is active when it is not) and no events
  are fabricated.
"""

from __future__ import annotations

import importlib.util
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from app.adapters.storage_adapter import EncryptedStorageAdapter
from app.models import CameraConfigEntry, DetectionRecord

__all__ = ["DetectionUnavailableError", "EventDetectionService", "UnavailableDetectionService"]


class DetectionUnavailableError(RuntimeError):
    """Raised when local detection cannot be started."""


class EventDetectionService(Protocol):
    """What the UI needs from local detection."""

    def status(self) -> dict[str, object]:
        """Return detection availability/processing status."""

    def on_frame(self, entry: CameraConfigEntry, frame: object) -> None:
        """Inspect one live frame (must never break streaming)."""

    def recent_events(self) -> list[dict[str, object]]:
        """Return recent detection events (newest first)."""


class UnavailableDetectionService:
    """Honest unavailable state until ai-recognition is merged.

    Args:
        storage: Adapter used to surface errors/detections.
        model_path: Expected local YOLO weights path.
    """

    def __init__(self, storage: EncryptedStorageAdapter, model_path: Path) -> None:
        self._storage = storage
        self._model_path = model_path
        self._lock = threading.Lock()
        self._frames_seen = 0
        self._pipeline: object | None = None
        self._sink: Callable[[str, object], object] | None = None
        self._error = ""

    @classmethod
    def probe(
        cls, storage: EncryptedStorageAdapter, model_path: Path
    ) -> EventDetectionService:
        """Return a live detection service if ai-recognition exists.

        Args:
            storage: Storage adapter for events/errors.
            model_path: Local model weights path to require.

        Returns:
            EventDetectionService: Live or honestly-unavailable service.
        """
        missing = [
            name
            for name in ("detection", "core", "events")
            if importlib.util.find_spec(name) is None
        ]
        if missing:
            service = cls(storage, model_path)
            service._error = (
                "Local detection pipeline not available: the "
                f"ai-recognition modules ({', '.join(missing)}) are "
                "not merged into this branch yet. Detection is OFF; "
                "no events are being produced."
            )
            return service
        if not model_path.exists():
            service = cls(storage, model_path)
            service._error = (
                f"Local detection model not found at {model_path}. "
                "Detection is OFF until a local model file is present; "
                "nothing is downloaded automatically."
            )
            return service
        return _LiveDetectionService(storage, model_path)

    def status(self) -> dict[str, object]:
        """Return unavailable status with the exact reason."""
        with self._lock:
            frames = self._frames_seen
        return {
            "available": False,
            "active": False,
            "processing": False,
            "frames_inspected": frames,
            "error": self._error,
            "model_path": str(self._model_path),
        }

    def on_frame(self, entry: CameraConfigEntry, frame: object) -> None:
        """Count inspected frames; produce no fabricated events."""
        with self._lock:
            self._frames_seen += 1

    def recent_events(self) -> list[dict[str, object]]:
        """Return stored real events (empty while unavailable)."""
        return self._storage.detections()


class _StorageReporter:
    """Reporter sink that forwards pipeline events to storage.

    The pipeline emits ``VisualEvent`` objects (events) and
    ``(class_name, track_id, confidence)`` detections through the
    ``Reporter`` interface.  This sink is the app's bridge: it
    converts both into ``DetectionRecord`` rows in the encrypted
    storage adapter's event list.  No events are fabricated here —
    only what the pipeline actually reported is stored.
    """

    def __init__(self, storage: EncryptedStorageAdapter, camera_id: str = "") -> None:
        self._storage = storage
        self._camera_id = camera_id
        self._lock = threading.Lock()

    def set_camera(self, camera_id: str) -> None:
        """Attribute subsequently reported events to this camera."""
        with self._lock:
            self._camera_id = camera_id

    def report(self, event: object) -> None:
        """Store one VisualEvent from the pipeline."""
        with self._lock:
            camera_id = self._camera_id
        timestamp_value = getattr(event, "timestamp", None)
        if isinstance(timestamp_value, (int, float)) and timestamp_value > 0:
            when = datetime.fromtimestamp(
                float(timestamp_value), tz=timezone.utc
            ).isoformat()
        else:
            when = datetime.now(timezone.utc).isoformat()
        self._storage.record_detection(
            DetectionRecord(
                camera_id=camera_id,
                kind=str(getattr(event, "event_type", "event")),
                timestamp=when,
                detail=str(getattr(event, "description", "") or ""),
            )
        )

    def report_detection(
        self, class_name: str, track_id: int | None, confidence: float
    ) -> None:
        """Store one tracked detection from the pipeline."""
        with self._lock:
            camera_id = self._camera_id
        self._storage.record_detection(
            DetectionRecord(
                camera_id=camera_id,
                kind="detection",
                timestamp=datetime.now(timezone.utc).isoformat(),
                detail=(
                    f"{class_name} (track {track_id}, "
                    f"confidence {confidence:.2f})"
                ),
            )
        )


class _LiveDetectionService:
    """Bridge to the core VisionPipeline when present.

    The real pipeline API is::

        VisionPipeline(config, video_source, detectors, tracker,
                       event_engine, reporter)
        pipeline.process_frame(VideoFrame) -> None

    Events/detections flow back out through the injected
    ``Reporter`` (see :class:`_StorageReporter`); ``process_frame``
    returns nothing, so the previous code that read events off a
    return value was broken by design and is replaced here.
    """

    def __init__(self, storage: EncryptedStorageAdapter, model_path: Path) -> None:
        self._storage = storage
        self._model_path = model_path
        self._lock = threading.Lock()
        self._frames_seen = 0
        self._pipeline: object | None = None
        self._source: object | None = None
        self._reporter: _StorageReporter | None = None
        self._error = ""
        self._start_error: str | None = None
        try:
            self._pipeline, self._source, self._reporter = self._build_pipeline()
        except Exception as err:  # noqa: BLE001 - reported honestly
            self._start_error = f"Local detection failed to start: {err}"
            self._storage.record_detection_error(self._start_error)

    def _build_pipeline(self) -> tuple[object, object, _StorageReporter]:
        """Construct the VisionPipeline from local files only."""
        from config.settings import ModelSettings, RuntimeConfig, VideoSettings
        from core.pipeline import VisionPipeline
        from detection.yolo_detector import YoloDetector
        from events.event_engine import EventEngine
        from tracking.bytetrack_tracker import ByteTrackTracker
        from video.live_frame_source import LiveFrameSource

        reporter = _StorageReporter(self._storage)
        source = LiveFrameSource(source_name="app-live")
        source.start()
        detector = YoloDetector(model_path=self._model_path, device="cpu")
        config = RuntimeConfig(
            models=ModelSettings(yolo_model_path=self._model_path),
            video=VideoSettings(source_path=None),
        )
        pipeline = VisionPipeline(
            config=config,
            video_source=source,
            detectors=[detector],
            tracker=ByteTrackTracker(),
            event_engine=EventEngine(config),
            reporter=reporter,
        )
        return pipeline, source, reporter

    def status(self) -> dict[str, object]:
        """Return live/unavailable detection status."""
        with self._lock:
            frames = self._frames_seen
        available = self._pipeline is not None
        return {
            "available": available,
            "active": available,
            "processing": available,
            "frames_inspected": frames,
            "error": self._start_error or "",
            "model_path": str(self._model_path),
        }

    def on_frame(self, entry: CameraConfigEntry, frame: object) -> None:
        """Feed one live frame to the local pipeline."""
        if self._pipeline is None or self._source is None or self._reporter is None:
            return
        with self._lock:
            self._frames_seen += 1
        self._reporter.set_camera(entry.camera_id)
        try:
            # LiveFrameSource wraps the raw array in a VideoFrame and
            # hands it to the pipeline; process_frame consumes it
            # synchronously and reports back via _StorageReporter.
            self._source.submit_frame(frame)  # type: ignore[attr-defined]
            queued = self._source.read()  # type: ignore[attr-defined]
            if queued is not None:
                self._pipeline.process_frame(queued)  # type: ignore[attr-defined]
        except Exception as err:  # noqa: BLE001 - never break streaming
            self._storage.record_detection_error(
                f"Detection error on {entry.camera_id}: {err}"
            )
            return

    def recent_events(self) -> list[dict[str, object]]:
        """Return stored real detection events."""
        return self._storage.detections()
