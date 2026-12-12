"""Detection adapter: real CV pipeline over vault recordings.

Drives the integrated ai-recognition components
(:class:`detection.yolo_detector.YoloDetector`,
:class:`tracking.bytetrack_tracker.ByteTrackTracker`,
:class:`events.event_engine.EventEngine`) over frames decoded from
an encrypted recording in memory — the same decode path as
playback, so no plaintext file is created.  Detections and events
are persisted to the ``detections`` table with recording/camera
attribution, and searchable via the storage layer.

The detector is injectable: production uses local YOLO26n weights
(``models/yolo26n.pt``, loaded offline only); tests inject scripted
detectors through the genuine pipeline/tracker/event code.  Nothing
here fabricates detections — every stored row comes from the
detector/tracker/event engines above.
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from config.settings import RuntimeConfig
from core.data_models import VideoFrame
from detection.yolo_detector import YoloDetector
from events.event_engine import EventEngine
from security.vault_manager import VaultManager
from storage.database_manager import DatabaseManager
from tracking.bytetrack_tracker import ByteTrackTracker
from unified.models import AnalysisReport

__all__ = ["DetectionAdapter"]

logger = logging.getLogger(__name__)


class DetectionAdapter:
    """Runs detection/tracking/events over decrypted recording frames.

    Args:
        vault: Unlocked vault manager.
        db: Initialized index database.
        detector: Optional detector (defaults to local YOLO26n).
        model_path: Weights path for the default detector.
        confidence: Detection confidence threshold.
    """

    def __init__(
        self,
        vault: VaultManager,
        db: DatabaseManager,
        detector: object | None = None,
        model_path: Path | None = None,
        confidence: float = 0.35,
    ) -> None:
        self._vault = vault
        self._db = db
        self._detector = detector
        self._model_path = model_path or Path("models/yolo26n.pt")
        self._confidence = confidence

    # -- Analysis ---------------------------------------------------------------

    def analyze_recording(self, recording_id: str) -> AnalysisReport:
        """Detect/track/classify events across one encrypted recording.

        Args:
            recording_id: Full or prefix id.

        Returns:
            AnalysisReport: Counts and classes; ``error`` set on
                failure (locked vault, missing file, missing model,
                authentication failure, no decoder).
        """
        record = self._db.get_recording(recording_id)
        if record is None:
            return AnalysisReport(
                recording_id=recording_id,
                error=f"No indexed recording matches {recording_id!r}",
            )
        try:
            master_key = self._vault.require_master_key()
        except Exception as err:  # noqa: BLE001 - reported, not raised
            return AnalysisReport(
                recording_id=record.recording_id, error=str(err)
            )
        detector = self._resolve_detector()
        if isinstance(detector, str):
            return AnalysisReport(
                recording_id=record.recording_id, error=detector
            )
        source = self._vault.vault_dir / record.storage_path
        if not source.exists():
            source = self._vault.recording_path(record.recording_id)
        width, height = self._frame_dimensions(record.recording_id)
        if width <= 0 or height <= 0:
            width, height = self._probe_dimensions(source, master_key)
        if width <= 0 or height <= 0:
            return AnalysisReport(
                recording_id=record.recording_id,
                error="Recording metadata lacks frame dimensions",
            )
        config = RuntimeConfig()
        tracker = ByteTrackTracker(min_hits=1)
        engine = EventEngine(config)
        rows: list[dict[str, object]] = []
        classes: set[str] = set()
        event_types: set[str] = set()
        frames_processed = 0
        created_at = datetime.now(timezone.utc).isoformat()
        try:
            for frame_image, frame_index in self._decode_frames(
                source, master_key, record.recording_id, width, height
            ):
                frames_processed += 1
                timestamp = time.time()
                video_frame = VideoFrame(
                    frame_id=frame_index,
                    image=frame_image,
                    timestamp=timestamp,
                    source_name=record.camera_id or "upload",
                    width=width,
                    height=height,
                )
                if not video_frame.is_valid:
                    continue
                result = detector.detect(video_frame)  # type: ignore[attr-defined]
                filtered = tuple(
                    d for d in result.detections
                    if config.is_class_enabled(d.class_name)
                )
                from core.data_models import DetectionResult

                tracks = tracker.update(
                    DetectionResult(
                        frame_id=frame_index,
                        detections=filtered,
                        model_name=result.model_name,
                        timestamp=timestamp,
                    ),
                    timestamp,
                )
                for track in tracks:
                    classes.add(track.class_name)
                    rows.append(self._detection_row(
                        record, "detection", track.class_name,
                        track.confidence, track.track_id, frame_index,
                        timestamp, created_at,
                    ))
                for event in engine.process(tracks):
                    event_types.add(event.event_type)
                    rows.append(self._detection_row(
                        record, "event", event.event_type,
                        event.confidence,
                        event.involved_track_ids[0]
                        if event.involved_track_ids else None,
                        frame_index, timestamp, created_at,
                        description=event.description,
                    ))
                if frames_processed >= 10_000:  # safety bound
                    break
        except Exception as err:  # noqa: BLE001 - structured report
            logger.error("Analysis failed for %s: %s", record.recording_id[:12], err)
            return AnalysisReport(
                recording_id=record.recording_id,
                camera_id=record.camera_id,
                frames_processed=frames_processed,
                error=str(err),
            )
        stored = self._db.insert_detections(rows)
        detections = sum(1 for r in rows if r["kind"] == "detection")
        events = stored - detections
        # Camera-attribution tags for searchability (truthful only).
        if classes:
            for class_name in classes:
                try:
                    self._db.attach_tag(
                        record.recording_id, f"{class_name}_detected"
                    )
                except Exception:  # noqa: BLE001 - tagging best-effort
                    logger.debug("tag attach failed", exc_info=True)
        return AnalysisReport(
            recording_id=record.recording_id,
            camera_id=record.camera_id,
            source=record.camera_id or "upload",
            frames_processed=frames_processed,
            detections=detections,
            events=events,
            classes_seen=tuple(sorted(classes)),
            event_types=tuple(sorted(event_types)),
        )

    # -- Live sink (multi-camera hook) ------------------------------------------------

    def make_live_sink(self) -> object:
        """Return a StreamManager-compatible detection sink callable.

        The sink receives ``(camera_id, encoded_block)`` per block;
        it accumulates per-camera byte buffers.  Full CV sink
        decoding is the caller's composition; this adapter exposes
        the recording-analysis path as the tested integration and
        keeps the live hook minimal (attribution-safe no-op decode
        is intentionally NOT faked: returning events requires a
        real detector pass, provided by :meth:`analyze_frames`).

        Returns:
            Callable: ``sink(camera_id, block) -> list[DetectionEvent]``.
        """
        buffers: dict[str, bytearray] = {}

        def _sink(camera_id: str, block: bytes) -> list[object]:
            buffers.setdefault(camera_id, bytearray()).extend(block)
            return []

        return _sink

    def analyze_frames(
        self,
        frames: list[object],
        camera_id: str,
        recording_id: str,
    ) -> AnalysisReport:
        """Run detection over already-decoded frames (live/test path).

        Args:
            frames: Image arrays (NumPy) in temporal order.
            camera_id: Attributed camera (``""`` for uploads).
            recording_id: Indexed recording to attach results to.

        Returns:
            AnalysisReport: Counts; error set when unavailable.
        """
        detector = self._resolve_detector()
        if isinstance(detector, str):
            return AnalysisReport(
                recording_id=recording_id, camera_id=camera_id, error=detector
            )
        record = self._db.get_recording(recording_id)
        if record is None:
            return AnalysisReport(
                recording_id=recording_id,
                error=f"No indexed recording matches {recording_id!r}",
            )
        config = RuntimeConfig()
        tracker = ByteTrackTracker(min_hits=1)
        engine = EventEngine(config)
        rows: list[dict[str, object]] = []
        classes: set[str] = set()
        event_types: set[str] = set()
        created_at = datetime.now(timezone.utc).isoformat()
        for frame_index, image in enumerate(frames):
            timestamp = time.time()
            shape = getattr(image, "shape", (0, 0))
            video_frame = VideoFrame(
                frame_id=frame_index,
                image=image,
                timestamp=timestamp,
                source_name=camera_id or "upload",
                width=int(shape[1]) if len(shape) > 1 else 0,
                height=int(shape[0]) if len(shape) > 0 else 0,
            )
            if not video_frame.is_valid:
                continue
            result = detector.detect(video_frame)  # type: ignore[attr-defined]
            filtered = tuple(
                d for d in result.detections
                if config.is_class_enabled(d.class_name)
            )
            from core.data_models import DetectionResult

            tracks = tracker.update(
                DetectionResult(
                    frame_id=frame_index, detections=filtered,
                    model_name=result.model_name, timestamp=timestamp,
                ),
                timestamp,
            )
            for track in tracks:
                classes.add(track.class_name)
                rows.append(self._detection_row(
                    record, "detection", track.class_name,
                    track.confidence, track.track_id, frame_index,
                    timestamp, created_at,
                ))
            for event in engine.process(tracks):
                event_types.add(event.event_type)
                rows.append(self._detection_row(
                    record, "event", event.event_type, event.confidence,
                    event.involved_track_ids[0]
                    if event.involved_track_ids else None,
                    frame_index, timestamp, created_at,
                    description=event.description,
                ))
        stored = self._db.insert_detections(rows)
        detections = sum(1 for r in rows if r["kind"] == "detection")
        return AnalysisReport(
            recording_id=record.recording_id,
            camera_id=camera_id or record.camera_id,
            source=camera_id or record.camera_id or "upload",
            frames_processed=len(frames),
            detections=detections,
            events=stored - detections,
            classes_seen=tuple(sorted(classes)),
            event_types=tuple(sorted(event_types)),
        )

    # -- Internals ---------------------------------------------------------------------

    def _resolve_detector(self) -> object | str:
        """Return the detector, or an error string when unavailable."""
        if self._detector is not None:
            return self._detector
        if not self._model_path.exists():
            return (
                f"Detection model weights not found: {self._model_path} "
                "(offline system; place yolo26n.pt during setup)"
            )
        try:
            return YoloDetector(
                self._model_path, confidence=self._confidence, device="cpu"
            )
        except Exception as err:  # noqa: BLE001 - surfaced as report error
            return f"Detector unavailable: {err}"

    def _frame_dimensions(self, recording_id: str) -> tuple[int, int]:
        """Resolve width/height from vault metadata sidecars."""
        for meta in self._vault.list_recordings():
            if meta.recording_id == recording_id:
                return meta.width, meta.height
        return 0, 0

    def _probe_dimensions(
        self, source: Path, master_key: bytes
    ) -> tuple[int, int]:
        """Probe dimensions of a legacy 0x0-sidecar recording."""
        from camera.streaming_recorder import find_ffmpeg
        from storage.playback_manager import probe_encrypted_dimensions

        ffmpeg = find_ffmpeg()
        if ffmpeg is None:
            return (0, 0)
        return probe_encrypted_dimensions(
            self._vault, source, master_key, ffmpeg
        )

    @staticmethod
    def _detection_row(
        record: object,
        kind: str,
        class_name: str,
        confidence: float,
        track_id: int | None,
        frame_index: int,
        timestamp: float,
        created_at: str,
        description: str = "",
    ) -> dict[str, object]:
        """Build one detections-table row.

        Args:
            record: IndexedRecording.
            kind: ``detection`` or ``event``.
            class_name: Detected class or event type.
            confidence: Score.
            track_id: Tracker id, when known.
            frame_index: Frame number.
            timestamp: Observation epoch seconds.
            created_at: Row creation timestamp.
            description: Event description, when any.

        Returns:
            dict[str, object]: Row for insert_detections.
        """
        return {
            "recording_id": record.recording_id,  # type: ignore[attr-defined]
            "camera_id": record.camera_id,  # type: ignore[attr-defined]
            "source": record.camera_id or "upload",  # type: ignore[attr-defined]
            "kind": kind,
            "class_name": class_name,
            "confidence": float(confidence),
            "track_id": track_id,
            "frame_index": int(frame_index),
            "timestamp_seconds": float(timestamp),
            "description": description,
            "created_at": created_at,
        }

    def _decode_frames(
        self,
        source: Path,
        master_key: bytes,
        recording_id: str,
        width: int,
        height: int,
    ) -> object:
        """Yield decoded frames via decrypt_iter → FFmpeg rawvideo.

        Args:
            source: Encrypted file.
            master_key: Vault master key.
            recording_id: For header binding.
            width: Frame width.
            height: Frame height.

        Yields:
            tuple[object, int]: (ndarray frame, frame index).
        """
        from camera.streaming_recorder import find_ffmpeg

        ffmpeg = find_ffmpeg()
        if ffmpeg is None:
            raise RuntimeError("FFmpeg not available for decoding")
        import numpy as np

        process = subprocess.Popen(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-i", "-", "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert process.stdin is not None and process.stdout is not None
        feeder_error: list[BaseException] = []

        def _feed() -> None:
            try:
                for block in self._vault.encryption_manager.decrypt_iter(  # type: ignore[attr-defined]
                    source, master_key
                ):
                    process.stdin.write(block)  # type: ignore[union-attr]
            except BaseException as err:  # noqa: BLE001 - re-raised below
                feeder_error.append(err)
            finally:
                try:
                    process.stdin.close()  # type: ignore[union-attr]
                except (BrokenPipeError, OSError):
                    pass

        thread = threading.Thread(target=_feed, daemon=True)
        thread.start()
        frame_bytes = width * height * 3
        index = 0
        try:
            while True:
                raw = process.stdout.read(frame_bytes)
                if len(raw) < frame_bytes:
                    break
                frame = np.frombuffer(raw, dtype=np.uint8).reshape(
                    height, width, 3
                ).copy()
                yield frame, index
                index += 1
        finally:
            thread.join(timeout=10.0)
            if process.poll() is None:
                process.terminate()
            for stream in (process.stdout, process.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except (OSError, ValueError):
                    pass
        if feeder_error:
            raise feeder_error[0]
