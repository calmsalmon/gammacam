"""Timed video recording lifecycle.

``VideoRecorder`` films for a configured duration measured with a
monotonic clock (never by counting frames), writes frames through
whichever configured codec the platform accepts, saves a uniquely
timestamped MP4 under the configured output directory, verifies the
file, and returns a structured :class:`RecordingResult`.  All
resources are released in ``finally`` blocks; incomplete files from
failed captures are removed.

The recorder works with any object exposing the manager's frame
interface (``read_frame``/``try_read_frame``/``info``/``config``), so
tests inject fakes instead of a physical camera.  Recording is
synchronous on the calling thread; no background threads are created.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Protocol

from camera.camera_manager import CameraManager
from camera.config import CameraConfig
from camera.exceptions import CameraConfigurationError, RecordingError
from camera.models import RecordingResult, RecordingStatus, _RecordingCounters

__all__ = ["VideoRecorder"]

logger = logging.getLogger(__name__)


class _WriterLike(Protocol):
    """Structural subset of ``cv2.VideoWriter`` used by the recorder."""

    def isOpened(self) -> bool:
        """Return whether the writer accepted the codec."""

    def write(self, frame: object) -> None:
        """Write one frame."""

    def release(self) -> None:
        """Flush and release the writer."""


WriterFactory = Callable[..., _WriterLike]
Clock = Callable[[], float]


def _default_writer_factory(
    filename: str, fourcc_code: int, fps: float, size: tuple[int, int]
) -> _WriterLike:
    """Create a real ``cv2.VideoWriter`` (lazy import).

    Args:
        filename: Output path as a string.
        fourcc_code: Integer codec code.
        fps: Frames per second stamped into the container.
        size: ``(width, height)`` frame size.

    Returns:
        _WriterLike: The writer handle.

    Raises:
        RecordingError: If OpenCV is not installed.
    """
    try:
        import cv2
    except ImportError as err:
        raise RecordingError(
            "OpenCV is not installed; run: pip install opencv-python"
        ) from err
    return cv2.VideoWriter(  # type: ignore[return-value]
        filename, fourcc_code, fps, size
    )


class VideoRecorder:
    """Records timed clips from a bound :class:`CameraManager`.

    Args:
        manager: Camera connection to record from.  It need not be
            open yet — recording opens it for the session and closes
            it afterwards, leaving the manager reusable.
        writer_factory: Injectable writer factory for tests.
        clock: Monotonic clock callable (seconds); injectable so
            tests can simulate elapsed time without real waiting.
    """

    def __init__(
        self,
        manager: CameraManager,
        writer_factory: WriterFactory | None = None,
        clock: Clock = time.monotonic,
        on_recorded: Callable[[RecordingResult], Path | None] | None = None,
    ) -> None:
        self._manager = manager
        self._writer_factory = writer_factory or _default_writer_factory
        self._clock = clock
        # Optional post-record hook (e.g. encrypted-vault storage).
        # Invoked only after a verified SUCCESS recording.
        self._on_recorded = on_recorded
        self._lock = threading.RLock()
        self._is_recording = False

    @property
    def config(self) -> CameraConfig:
        """Return the manager's camera configuration."""
        return self._manager.config

    @property
    def is_recording(self) -> bool:
        """Return True while a recording is in progress."""
        with self._lock:
            return self._is_recording

    # -- Public recording API ----------------------------------------------------

    def record(
        self,
        duration_seconds: float | None = None,
        output_dir: Path | None = None,
    ) -> RecordingResult:
        """Record one clip and return its structured result.

        Opens the camera (if needed), verifies the output directory,
        films for the requested duration using the monotonic clock,
        then verifies the saved file.  A result with
        ``status=SUCCESS`` is returned **only** when a non-empty file
        exists on disk; failures return a ``FAILURE`` result with the
        error detail (unexpected interruptions also clean up the
        partial file before propagating as a failure result, except
        ``KeyboardInterrupt`` which is re-raised after cleanup).

        Args:
            duration_seconds: Clip length; defaults to the config's
                ``duration_seconds`` (10 s by default).
            output_dir: Override for the configured output directory.

        Returns:
            RecordingResult: Outcome with path, actual resolution,
                measured fps, frame count, and error detail.
        """
        config = self._manager.config
        duration = (
            float(duration_seconds)
            if duration_seconds is not None
            else config.duration_seconds
        )
        if duration <= 0:
            raise CameraConfigurationError(
                f"duration_seconds must be positive, got {duration}"
            )
        target_dir = (
            Path(output_dir) if output_dir is not None else config.output_dir
        )

        with self._lock:
            if self._is_recording:
                return RecordingResult(
                    status=RecordingStatus.FAILURE,
                    output_path=None,
                    requested_duration_seconds=duration,
                    requested_fps=config.fps,
                    error="A recording is already in progress on this "
                    "recorder instance",
                    camera_index=config.camera_index,
                )
            self._is_recording = True
        try:
            return self._record_inner(duration, target_dir)
        finally:
            with self._lock:
                self._is_recording = False

    # -- Recording internals -------------------------------------------------------

    def _record_inner(
        self, duration: float, target_dir: Path
    ) -> RecordingResult:
        """Run one recording session end to end.

        Args:
            duration: Requested seconds to film.
            target_dir: Directory the clip is written to.

        Returns:
            RecordingResult: Verified outcome.
        """
        config = self._manager.config
        counters = _RecordingCounters()
        output_path = self._unique_output_path(target_dir)
        writer: _WriterLike | None = None
        codec_used = ""
        width = height = 0
        opened_here = False
        started = self._clock()
        try:
            self._ensure_output_dir(target_dir)
            opened_here = self._open_manager()
            info = self._manager.info
            width = info.width if info else config.width
            height = info.height if info else config.height
            if width <= 0 or height <= 0:
                width, height = config.resolution

            writer, codec_used, output_path = self._open_writer(
                output_path, config, width, height
            )
            logger.info(
                "Recording started: %s (%.1fs requested, %s, %dx%d)",
                output_path.name, duration, codec_used, width, height,
            )
            counters.started_at = self._clock()
            self._capture_loop(writer, duration, counters)
            elapsed = self._clock() - counters.started_at
            actual_fps = (
                counters.frames_captured / elapsed if elapsed > 0 else 0.0
            )

            writer.release()
            writer = None
            self._verify_output(output_path, counters)
            logger.info(
                "Recording completed: %s (%d frames, %.1f fps actual, "
                "%.2fs)", output_path, counters.frames_captured,
                actual_fps, elapsed,
            )
            result = RecordingResult(
                status=RecordingStatus.SUCCESS,
                output_path=output_path,
                requested_duration_seconds=duration,
                actual_duration_seconds=elapsed,
                width=width,
                height=height,
                requested_fps=config.fps,
                actual_fps=actual_fps,
                frames_captured=counters.frames_captured,
                codec=codec_used,
                camera_index=config.camera_index,
            )
            return self._apply_post_record_hook(result)
        except KeyboardInterrupt:
            self._cleanup_partial(writer, output_path)
            raise
        except Exception as err:  # failure result, never fake success
            elapsed = max(0.0, self._clock() - counters.started_at) \
                if counters.started_at else 0.0
            logger.error("Recording failed: %s", err)
            self._cleanup_partial(writer, output_path)
            return RecordingResult(
                status=RecordingStatus.FAILURE,
                output_path=None,
                requested_duration_seconds=duration,
                actual_duration_seconds=elapsed,
                width=width,
                height=height,
                requested_fps=config.fps,
                actual_fps=(
                    counters.frames_captured / elapsed if elapsed > 0 else 0.0
                ),
                frames_captured=counters.frames_captured,
                codec=codec_used,
                error=str(err),
                camera_index=config.camera_index,
            )
        finally:
            if writer is not None:
                writer.release()
            if opened_here:
                self._manager.close()
            if not started:
                pass  # explicit no-op guard for linters

    def _apply_post_record_hook(
        self, result: RecordingResult
    ) -> RecordingResult:
        """Run the optional post-record hook (vault encryption).

        A hook failure is logged and swallowed: the recording itself
        already succeeded and remains valid plaintext.  The hook may
        return the encrypted file's path, attached to the result.

        Args:
            result: Verified successful recording result.

        Returns:
            RecordingResult: Result with ``encrypted_path`` attached
                when the hook produced one.
        """
        if self._on_recorded is None:
            return result
        try:
            encrypted = self._on_recorded(result)
        except Exception:  # noqa: BLE001 - hook must not lose a good recording
            logger.exception(
                "Post-record hook failed; recording remains plaintext"
            )
            return result
        if encrypted is None:
            return result
        from dataclasses import replace

        return replace(result, encrypted_path=Path(encrypted))

    def _capture_loop(
        self,
        writer: _WriterLike,
        duration: float,
        counters: _RecordingCounters,
    ) -> None:
        """Write frames until the monotonic deadline passes.

        Transient empty reads are counted and skipped; sustained
        failure raises :class:`~camera.exceptions.FrameAcquisitionError`
        via the manager, which the caller converts to a failure result.

        Args:
            writer: Open video writer.
            duration: Seconds to film.
            counters: Mutable counters updated in place.

        Raises:
            RecordingError: If no valid frame arrives before the
                deadline (camera stalled).
        """
        deadline = counters.started_at + duration
        while self._clock() < deadline:
            frame = self._manager.try_read_frame()
            if frame is None:
                counters.frames_dropped += 1
                continue
            writer.write(frame)
            counters.frames_captured += 1
        if counters.frames_captured == 0:
            raise RecordingError(
                "Recording produced no valid frames before the "
                "deadline; camera may have stalled"
            )

    # -- Helpers ---------------------------------------------------------------------

    def _ensure_output_dir(self, target_dir: Path) -> None:
        """Create the output directory, surfacing permission errors.

        Args:
            target_dir: Directory to create.

        Raises:
            RecordingError: If the directory cannot be created or is
                not writable.
        """
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            raise RecordingError(
                f"Cannot create output directory {target_dir}: {err}"
            ) from err
        if not target_dir.is_dir():
            raise RecordingError(
                f"Output path {target_dir} is not a directory"
            )

    def _open_manager(self) -> bool:
        """Open the camera if closed.

        Returns:
            bool: True when this session opened it (and must close it).
        """
        if self._manager.is_open:
            return False
        self._manager.open()
        return True

    def _open_writer(
        self,
        output_path: Path,
        config: CameraConfig,
        width: int,
        height: int,
    ) -> tuple[_WriterLike, str, Path]:
        """Open a writer with the first codec the platform accepts.

        Tries each configured codec in order; a codec whose writer
        reports ``isOpened() == False`` is released and the next is
        attempted.  The MJPG fallback writes an ``.avi`` container,
        so the filename extension follows the codec that succeeded.

        Args:
            output_path: Initially chosen MP4 path.
            config: Camera configuration (codec preference).
            width: Frame width.
            height: Frame height.

        Returns:
            tuple[_WriterLike, str, Path]: Open writer, codec used,
                and the path actually written (``.avi`` for MJPG).

        Raises:
            RecordingError: If every codec fails.
        """
        try:
            import cv2
        except ImportError:
            cv2 = None  # type: ignore[assignment]
        last_path = output_path
        for codec in config.codec_preference:
            candidate = output_path
            if codec.upper() == "MJPG" and candidate.suffix.lower() != ".avi":
                candidate = candidate.with_suffix(".avi")
            last_path = candidate
            writer = self._writer_factory(
                str(candidate),
                self._fourcc(codec, cv2),
                float(config.fps),
                (width, height),
            )
            if writer.isOpened():
                return writer, codec, candidate
            writer.release()
            logger.warning("Codec %s unavailable; trying next", codec)
        raise RecordingError(
            "No usable video codec succeeded "
            f"(tried: {', '.join(config.codec_preference)}); "
            f"output would have been {last_path}"
        )

    @staticmethod
    def _fourcc(codec: str, cv2_module: object | None) -> int:
        """Convert a 4-character codec code to OpenCV's integer form.

        Args:
            codec: Four-character code, e.g. ``"mp4v"``.
            cv2_module: Imported ``cv2`` module, or ``None``.

        Returns:
            int: FourCC integer code.
        """
        if cv2_module is not None:
            fourcc = getattr(cv2_module, "VideoWriter_fourcc", None)
            if callable(fourcc):
                return int(fourcc(*codec))
        chars = codec.ljust(4)[:4]
        code = 0
        for index, char in enumerate(chars):
            code |= ord(char) << (8 * index)
        return code

    @staticmethod
    def _unique_output_path(target_dir: Path) -> Path:
        """Return a timestamped path that does not yet exist.

        Args:
            target_dir: Output directory.

        Returns:
            Path: ``recording_YYYYMMDD_HHMMSS.mp4`` (suffixed with a
                counter if that name is already taken).
        """
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        candidate = target_dir / f"recording_{stamp}.mp4"
        counter = 1
        while candidate.exists():
            counter += 1
            candidate = target_dir / f"recording_{stamp}_{counter}.mp4"
        return candidate

    @staticmethod
    def _verify_output(output_path: Path, counters: _RecordingCounters) -> None:
        """Verify the written file exists and is non-empty.

        Args:
            output_path: File the writer produced.
            counters: Counters for error reporting.

        Raises:
            RecordingError: If the file is missing or empty.
        """
        if not output_path.exists():
            raise RecordingError(
                f"Writer reported success but {output_path} was not created"
            )
        if output_path.stat().st_size == 0:
            raise RecordingError(
                f"Recording {output_path} is empty after "
                f"{counters.frames_captured} frame(s); treating as failure"
            )

    @staticmethod
    def _cleanup_partial(
        writer: _WriterLike | None, output_path: Path
    ) -> None:
        """Release the writer and delete an incomplete file.

        Args:
            writer: Possibly-open writer to release first.
            output_path: Partial file to remove when present.
        """
        if writer is not None:
            try:
                writer.release()
            except Exception:  # noqa: BLE001 - cleanup must not mask errors
                logger.debug("Writer release during cleanup raised", exc_info=True)
        try:
            if output_path.exists():
                output_path.unlink()
        except OSError:
            logger.debug("Could not delete partial %s", output_path, exc_info=True)


__all__ += ["_WriterLike"]
