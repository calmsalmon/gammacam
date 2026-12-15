"""LiveStreamService: real-time preview streams for selected cameras.

Owns one capture thread per *displayed* camera. Frames are
JPEG-encoded once and fanned out through LatestFrameBuffer slots;
the HTTP layer serves them as MJPEG. Streams are only created for
cameras the user actually selects (hard cap ``max_live_streams``),
support bounded reconnect with backoff, and report honest state:
a disconnected camera shows its real error, never fake footage.
Mock cameras are stamped "MOCK CAMERA" on every frame.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone

from app.adapters.camera_adapter import CameraAdapter, FrameSourceError, build_adapter
from app.frames import LatestFrameBuffer, encode_jpeg
from app.models import CameraConfigEntry, StreamSnapshot, StreamStatus

__all__ = ["LiveStreamService", "StreamLimitError"]


def _now_iso() -> str:
    """Return the current UTC time as ISO-8601."""
    return datetime.now(timezone.utc).isoformat()


class StreamLimitError(RuntimeError):
    """Raised when opening a stream would exceed the decoder cap."""


class _StreamJob:
    """Internal per-camera stream job."""

    def __init__(self, entry: CameraConfigEntry, adapter: CameraAdapter) -> None:
        self.entry = entry
        self.adapter = adapter
        self.buffer = LatestFrameBuffer()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.lock = threading.Lock()
        self.status = StreamStatus.STOPPED
        self.frames_sent = 0
        self.reconnect_attempts = 0
        self.last_error = ""
        self.last_frame_at = ""
        self.started_at = ""


class LiveStreamService:
    """Open/close/report/reconnect live camera streams.

    Args:
        cameras: Persisted camera definitions.
        adapter_factory: Injectable adapter builder (tests).
        max_streams: Hard cap on simultaneous decoded streams.
        max_reconnect_attempts: Bounded reconnect tries per start.
        reconnect_backoff_seconds: Base backoff (doubled per attempt).
        jpeg_quality: MJPEG quality (1..100).
        frame_hook: Optional ``(entry, frame) -> None`` observer,
            used by the detection adapter to inspect live frames
            without coupling this service to any CV library.
    """

    def __init__(
        self,
        cameras: list[CameraConfigEntry],
        adapter_factory: Callable[[CameraConfigEntry], CameraAdapter] = build_adapter,
        max_streams: int = 16,
        max_reconnect_attempts: int = 5,
        reconnect_backoff_seconds: float = 1.0,
        jpeg_quality: int = 80,
        frame_hook: Callable[[CameraConfigEntry, object], None] | None = None,
    ) -> None:
        self._cameras = {c.camera_id: c for c in cameras}
        self._factory = adapter_factory
        self._max_streams = max(1, max_streams)
        self._max_reconnects = max(0, max_reconnect_attempts)
        self._backoff = max(0.0, reconnect_backoff_seconds)
        self._quality = jpeg_quality
        self._frame_hook = frame_hook
        self._jobs: dict[str, _StreamJob] = {}
        self._lock = threading.RLock()

    # -- Camera registry ---------------------------------------------------------

    def set_cameras(self, cameras: list[CameraConfigEntry]) -> None:
        """Replace the camera definitions (stops removed streams)."""
        with self._lock:
            new_ids = {c.camera_id for c in cameras}
            for camera_id in [cid for cid in self._jobs if cid not in new_ids]:
                self._stop_locked(camera_id)
            self._cameras = {c.camera_id: c for c in cameras}

    def cameras(self) -> list[CameraConfigEntry]:
        """Return all camera definitions."""
        with self._lock:
            return list(self._cameras.values())

    def camera(self, camera_id: str) -> CameraConfigEntry:
        """Return one camera definition.

        Raises:
            KeyError: If the camera is unknown.
        """
        with self._lock:
            try:
                return self._cameras[camera_id]
            except KeyError:
                raise KeyError(f"Unknown camera {camera_id!r}") from None

    # -- Lifecycle ---------------------------------------------------------------

    def open_stream(self, camera_id: str) -> StreamSnapshot:
        """Start (or keep) the live stream for one camera.

        Args:
            camera_id: Camera to display.

        Returns:
            StreamSnapshot: State right after the request.

        Raises:
            KeyError: Unknown camera.
            StreamLimitError: Decoder cap reached.
            ValueError: Camera is disabled in configuration.
        """
        with self._lock:
            entry = self.camera(camera_id)
            if not entry.enabled:
                raise ValueError(f"Camera {camera_id} is disabled")
            existing = self._jobs.get(camera_id)
            if existing is not None and existing.thread is not None and existing.thread.is_alive():
                return self._snapshot(existing)
            active = sum(1 for j in self._jobs.values() if j.thread is not None and j.thread.is_alive())
            if active >= self._max_streams:
                raise StreamLimitError(
                    f"Live stream limit reached ({self._max_streams}); "
                    "close a displayed camera first"
                )
            job = _StreamJob(entry, self._factory(entry))
            job.status = StreamStatus.STARTING
            job.started_at = _now_iso()
            self._jobs[camera_id] = job
            thread = threading.Thread(
                target=self._run_job,
                args=(job,),
                daemon=True,
                name=f"live-{camera_id}",
            )
            job.thread = thread
            thread.start()
            return self._snapshot(job)

    def close_stream(self, camera_id: str) -> StreamSnapshot:
        """Close one stream and release its camera.

        Args:
            camera_id: Camera to stop displaying.
        """
        with self._lock:
            job = self._jobs.get(camera_id)
            if job is None:
                entry = self.camera(camera_id)
                return StreamSnapshot(
                    camera_id=camera_id,
                    status=StreamStatus.STOPPED,
                    is_mock=entry.is_mock,
                )
            snapshot = self._stop_locked(camera_id, keep_job=False)
            return snapshot

    def close_all(self) -> None:
        """Close every live stream (shutdown cleanup)."""
        with self._lock:
            for camera_id in list(self._jobs):
                self._stop_locked(camera_id)

    def _stop_locked(self, camera_id: str, keep_job: bool = False) -> StreamSnapshot:
        """Stop a job while the service lock is held."""
        job = self._jobs.pop(camera_id) if not keep_job else self._jobs.get(camera_id)
        assert job is not None
        job.stop_event.set()
        thread = job.thread
        snapshot = StreamSnapshot(
            camera_id=camera_id,
            status=StreamStatus.STOPPED,
            is_mock=job.entry.is_mock,
            has_frame=job.buffer.latest() is not None,
            frames_sent=job.frames_sent,
            reconnect_attempts=job.reconnect_attempts,
            last_frame_at=job.last_frame_at,
            last_error=job.last_error,
            started_at=job.started_at,
        )
        if thread is not None:
            thread.join(timeout=5.0)
        try:
            job.adapter.close()
        except Exception:  # noqa: BLE001 - cleanup must not mask shutdown
            pass
        return snapshot

    # -- Status ------------------------------------------------------------------

    def snapshot(self, camera_id: str) -> StreamSnapshot:
        """Return the current status of one camera stream."""
        with self._lock:
            entry = self.camera(camera_id)
            job = self._jobs.get(camera_id)
            if job is None:
                return StreamSnapshot(
                    camera_id=camera_id,
                    status=StreamStatus.STOPPED,
                    is_mock=entry.is_mock,
                )
            return self._snapshot(job)

    def snapshots(self) -> list[StreamSnapshot]:
        """Return status snapshots for every configured camera."""
        with self._lock:
            return [self.snapshot(c.camera_id) for c in self._cameras.values()]

    def buffer_for(self, camera_id: str) -> LatestFrameBuffer | None:
        """Return the frame buffer for an active stream, or None."""
        with self._lock:
            job = self._jobs.get(camera_id)
            return job.buffer if job is not None else None

    def _snapshot(self, job: _StreamJob) -> StreamSnapshot:
        """Build a snapshot from a job (lock held or job-local fields)."""
        return StreamSnapshot(
            camera_id=job.entry.camera_id,
            status=job.status,
            is_mock=job.entry.is_mock,
            has_frame=job.buffer.latest() is not None,
            frames_sent=job.frames_sent,
            reconnect_attempts=job.reconnect_attempts,
            last_frame_at=job.last_frame_at,
            last_error=job.last_error,
            started_at=job.started_at,
        )

    # -- Capture loop --------------------------------------------------------------

    def _run_job(self, job: _StreamJob) -> None:
        """Capture loop with bounded exponential-backoff reconnect."""
        attempts = 0
        while not job.stop_event.is_set():
            try:
                job.adapter.open()
            except Exception as err:  # noqa: BLE001 - reported, not hidden
                if not self._register_failure(job, err, attempts):
                    return
                attempts += 1
                continue
            job.status = StreamStatus.LIVE
            job.last_error = ""
            try:
                for frame in job.adapter.frames(job.stop_event):
                    if job.stop_event.is_set():
                        break
                    jpeg = self._encode(job, frame)
                    if jpeg is None:
                        continue
                    job.buffer.put(jpeg)
                    job.frames_sent += 1
                    job.last_frame_at = _now_iso()
                    attempts = 0
                    job.reconnect_attempts = 0
                    if self._frame_hook is not None:
                        try:
                            self._frame_hook(job.entry, frame)
                        except Exception:  # noqa: BLE001 - hook never breaks streaming
                            pass
            except Exception as err:  # noqa: BLE001 - reported, not hidden
                try:
                    job.adapter.close()
                except Exception:  # noqa: BLE001
                    pass
                if job.stop_event.is_set():
                    return
                if not self._register_failure(job, err, attempts):
                    return
                attempts += 1
                continue
            # frames() ended cleanly (stop requested or source exhausted)
            try:
                job.adapter.close()
            except Exception:  # noqa: BLE001
                pass
            if job.stop_event.is_set():
                return
            err = FrameSourceError(
                f"Stream for {job.entry.camera_id} ended unexpectedly"
            )
            if not self._register_failure(job, err, attempts):
                return
            attempts += 1
        job.status = StreamStatus.STOPPED

    def _register_failure(self, job: _StreamJob, err: Exception, attempts: int) -> bool:
        """Record a failure; return True if a reconnect should follow."""
        job.last_error = str(err)
        job.reconnect_attempts = attempts + 1
        if attempts >= self._max_reconnects:
            job.status = StreamStatus.DISCONNECTED
            return False
        job.status = StreamStatus.RECONNECTING if attempts else StreamStatus.ERROR
        backoff = self._backoff * (2 ** attempts)
        if backoff > 0:
            job.stop_event.wait(timeout=backoff)
        return not job.stop_event.is_set()

    def _encode(self, job: _StreamJob, frame: object) -> bytes | None:
        """JPEG-encode one frame, stamping mock frames honestly."""
        try:
            if job.entry.is_mock:
                frame = self._stamp_mock(frame, job.entry)
            return encode_jpeg(frame, quality=self._quality)
        except Exception:  # noqa: BLE001 - bad frame skips, stream continues
            return None

    @staticmethod
    def _stamp_mock(frame: object, entry: CameraConfigEntry) -> object:
        """Draw a MOCK CAMERA banner so demo footage is unmistakable."""
        import cv2
        import numpy as np

        if not isinstance(frame, np.ndarray) or frame.size == 0:
            return frame
        stamped = frame.copy()
        cv2.rectangle(stamped, (0, 0), (stamped.shape[1], 34), (0, 0, 180), -1)
        cv2.putText(
            stamped,
            "MOCK CAMERA - DEMO ONLY",
            (10, 24),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
        return stamped

    @staticmethod
    def _touch_time() -> float:
        """Return monotonic time (kept for injectable-clock tests)."""
        return time.monotonic()
