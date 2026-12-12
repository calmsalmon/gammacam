"""Main processing pipeline coordinating the five layers.

Data flow (exactly as specified)::

    Video Input -> Frame Normalization -> AI Detection (YOLO26)
    -> Detection Filtering -> Object Tracking (ByteTrack)
    -> Event Intelligence -> Event Filtering -> Structured Output
    -> Console Reporter

The pipeline is constructed by dependency injection: it receives a
video source, one or more detectors, a tracker, an event engine, a
reporter, and a runtime config.  Layers never reach into each other;
the pipeline is the only coordinator.  Runtime configuration changes
(through the injected :class:`RuntimeConfig`) take effect on the very
next frame.
"""

from __future__ import annotations

import threading
import time

from config.settings import RuntimeConfig
from core.data_models import DetectionResult, VideoFrame
from events.event_engine import EventEngine
from interfaces.detector_interface import Detector
from interfaces.reporter_interface import Reporter
from interfaces.tracker_interface import ObjectTracker
from interfaces.video_source_interface import VideoSource

__all__ = ["VisionPipeline"]


class VisionPipeline:
    """Coordinates video input, detection, tracking, events, output.

    Args:
        config: Runtime configuration (single source of truth for
            toggles and thresholds).
        video_source: Layer 1 video input.
        detectors: Layer 2 detectors (primary + optional package).
        tracker: Layer 3 object tracker.
        event_engine: Layer 4 event intelligence.
        reporter: Layer 5 output sink.
    """

    def __init__(
        self,
        config: RuntimeConfig,
        video_source: VideoSource,
        detectors: list[Detector],
        tracker: ObjectTracker,
        event_engine: EventEngine,
        reporter: Reporter,
    ) -> None:
        self._config = config
        self._video_source = video_source
        self._detectors = list(detectors)
        self._tracker = tracker
        self._event_engine = event_engine
        self._reporter = reporter
        self._stop_requested = threading.Event()
        self._processed_frames = 0
        self._reported_detections: set[tuple[int, str]] = set()

    # -- Runtime configuration (public interface) ----------------------------

    def set_detection_enabled(self, category: str, enabled: bool) -> None:
        """Enable/disable a detection category while running.

        Args:
            category: Detection category name.
            enabled: New state.
        """
        self._config.set_detection_enabled(category, enabled)

    def set_event_enabled(self, event_type: str, enabled: bool) -> None:
        """Enable/disable an event type while running.

        Args:
            event_type: Event type name.
            enabled: New state.
        """
        self._config.set_event_enabled(event_type, enabled)

    def get_detection_settings(self) -> dict[str, bool]:
        """Return a snapshot of the detection settings."""
        return self._config.get_detection_settings()

    def get_event_settings(self) -> dict[str, bool]:
        """Return a snapshot of the event settings."""
        return self._config.get_event_settings()

    def enable_all_detections(self) -> None:
        """Enable every detection category."""
        self._config.enable_all_detections()

    def disable_all_detections(self) -> None:
        """Disable every detection category."""
        self._config.disable_all_detections()

    def enable_all_events(self) -> None:
        """Enable every event type."""
        self._config.enable_all_events()

    def disable_all_events(self) -> None:
        """Disable every event type."""
        self._config.disable_all_events()

    # -- Lifecycle -----------------------------------------------------------

    def start(self) -> None:
        """Start the video source."""
        self._video_source.start()

    def stop(self) -> None:
        """Stop processing and release the video source."""
        self._stop_requested.set()
        self._video_source.stop()

    def request_stop(self) -> None:
        """Ask the run loop to stop after the current frame."""
        self._stop_requested.set()

    @property
    def is_running(self) -> bool:
        """Return True while the run loop has not been stopped."""
        return not self._stop_requested.is_set()

    @property
    def processed_frames(self) -> int:
        """Return how many frames have been processed so far."""
        return self._processed_frames

    # -- Frame processing ------------------------------------------------------

    def process_frame(self, frame: VideoFrame) -> None:
        """Process a single frame through all five layers.

        Invalid frames (``None`` image / empty shape) are skipped
        gracefully instead of crashing the pipeline.

        Args:
            frame: Normalized frame from the video source.
        """
        if frame is None or not frame.is_valid:
            return
        self._processed_frames += 1

        # Layer 2: detection (all configured detectors).
        frame_detections = []
        for detector in self._detectors:
            result = detector.detect(frame)
            frame_detections.extend(result.detections)

        # Detection filtering: respect runtime category toggles.
        # Disabled categories never reach tracking, reporting, or events.
        filtered = tuple(
            d for d in frame_detections if self._config.is_class_enabled(d.class_name)
        )
        detection_result = DetectionResult(
            frame_id=frame.frame_id,
            detections=filtered,
            inference_ms=0.0,
            model_name="+".join(d.model_name for d in self._detectors),
            timestamp=frame.timestamp,
        )

        # Layer 3: tracking.
        tracks = self._tracker.update(detection_result, frame.timestamp)
        self._tracker.expire_old_tracks(frame.timestamp)
        trim = getattr(self._tracker, "trim_history", None)
        if callable(trim):
            trim()

        # Detection reporting (once per track/class pair).
        for track in tracks:
            key = (track.track_id, track.class_name)
            if key not in self._reported_detections:
                self._reported_detections.add(key)
                self._reporter.report_detection(
                    track.class_name, track.track_id, track.confidence
                )
            # Forget stale pairs so memory stays bounded.
            if len(self._reported_detections) > 10000:
                self._reported_detections.clear()
                self._reported_detections.add(key)

        # Layer 4: event intelligence.
        events = self._event_engine.process(tracks)

        # Layer 5: structured output.
        for event in events:
            self._reporter.report(event)

    def run(self, max_frames: int | None = None) -> int:
        """Run the pipeline until the source is exhausted or stopped.

        Args:
            max_frames: Optional cap on frames to process.

        Returns:
            int: Number of frames processed in this run.
        """
        processed_this_run = 0
        try:
            while not self._stop_requested.is_set():
                if max_frames is not None and processed_this_run >= max_frames:
                    break
                frame = self._video_source.read()
                if frame is None:
                    # Live sources return None when momentarily empty;
                    # file sources return None at end of stream.  Stop
                    # after a short idle spin for live sources.
                    if self._is_live_source():
                        time.sleep(0.01)
                        continue
                    break
                # Frame processing interval.
                interval = max(1, self._config.video.frame_interval)
                if frame.frame_id % interval != 0:
                    continue
                self.process_frame(frame)
                processed_this_run += 1
        except KeyboardInterrupt:
            # Graceful interruption: stop cleanly.
            self.request_stop()
        finally:
            self._video_source.stop()
        return processed_this_run

    def _is_live_source(self) -> bool:
        """Return True when the source is a live (queue) source."""
        return type(self._video_source).__name__ == "LiveFrameSource"
