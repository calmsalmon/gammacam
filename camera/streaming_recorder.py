"""Plaintext-file-free streaming recorder.

Pipeline per recording::

    CameraManager frames
      -> FFmpeg subprocess stdin   (rawvideo, bgr24)
      -> FFmpeg subprocess stdout  (H.264 in Matroska, streamed)
      -> bounded queue (reader thread)
      -> store callback            (vault chunk encryption)

No plaintext video file is ever created.  Memory stays bounded:
frames are written one at a time, encoded output is drained in
fixed-size blocks through a bounded queue, and encryption re-buffers
to its own chunk size.  (Frames and encoder buffers necessarily
exist in RAM; CPython cannot guarantee secure erasure of RAM — see
``security/README.md``.)

FFmpeg is located via the bundled ``imageio-ffmpeg`` binary first,
then ``PATH``.  When neither is available the recorder fails with a
clear error — it **never** silently falls back to writing a
plaintext temporary file.
"""

from __future__ import annotations

import logging
import queue
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Protocol

from camera.camera_manager import CameraManager
from camera.config import CameraConfig
from camera.exceptions import CameraConfigurationError
from camera.models import RecordingResult, RecordingStatus, _RecordingCounters

__all__ = ["StreamingRecorder", "find_ffmpeg"]

logger = logging.getLogger(__name__)

_READ_SIZE = 256 * 1024  # bytes per stdout read
_QUEUE_BLOCKS = 8  # bounded hand-off between reader thread and encryptor


class _ProcessLike(Protocol):
    """Structural subset of ``subprocess.Popen`` used here."""

    stdin: object
    stdout: object
    stderr: object

    def poll(self) -> int | None:
        """Return the exit code, or None while running."""

    def terminate(self) -> None:
        """Ask the process to exit."""

    def wait(self, timeout: float | None = None) -> int:
        """Wait for exit and return the code."""

    def kill(self) -> None:
        """Force-kill the process."""


ProcessFactory = Callable[..., _ProcessLike]


def find_ffmpeg() -> str | None:
    """Locate an FFmpeg executable (bundled binary, then PATH).

    Returns:
        str | None: Path to the executable, or ``None`` when absent.
    """
    try:
        import imageio_ffmpeg

        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and Path(bundled).exists():
            return bundled
    except (ImportError, OSError):
        pass
    return shutil.which("ffmpeg")


def _default_process_factory(
    command: list[str],
) -> _ProcessLike:
    """Launch FFmpeg with piped stdin/stdout (stderr inherited to DEVNULL tail).

    Args:
        command: Full FFmpeg argument list.

    Returns:
        _ProcessLike: The running process.
    """
    return subprocess.Popen(  # type: ignore[return-value]
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


class StreamingRecorder:
    """Records camera frames through FFmpeg straight into a store callback.

    Args:
        manager: Camera connection (opened/closed per session).
        store: Callable receiving the encoded-byte iterator (plus the
            recording counters for metadata) and returning the stored
            artifact path (e.g. the vault ``.enc`` file) or ``None``.
            Typically ``VaultManager.store_stream``-based.
        ffmpeg_path: Explicit FFmpeg executable override.
        process_factory: Injectable process factory for tests.
        clock: Monotonic clock (injectable for tests).
    """

    def __init__(
        self,
        manager: CameraManager,
        store: Callable[..., object],
        ffmpeg_path: str | None = None,
        process_factory: ProcessFactory | None = None,
        clock: Callable[[], float] = time.monotonic,
        commit_store: Callable[[object], Path] | None = None,
        discard_store: Callable[[object], None] | None = None,
    ) -> None:
        """Initialize the streaming recorder.

        Two store contracts are supported:

        - **Simple:** ``store`` returns the stored artifact ``Path``
          directly (finalized inside the callback).
        - **Two-phase (recommended for vaults):** ``store`` stages
          (``VaultManager.store_stream(..., finalize=False)``) and
          returns its metadata; ``commit_store(metadata)`` is called
          by the recorder *only after* FFmpeg exits cleanly, and
          ``discard_store(metadata)`` on any failure — so a failed
          encode never leaves a valid-looking vault entry.

        Args:
            manager: Camera connection (opened/closed per session).
            store: Chunk consumer (see contracts above).
            ffmpeg_path: Explicit FFmpeg executable override.
            process_factory: Injectable process factory for tests.
            clock: Monotonic clock (injectable for tests).
            commit_store: Finalizes a staged store after clean exit.
            discard_store: Cleans up a staged store on failure.
        """
        self._manager = manager
        self._store = store
        self._commit_store = commit_store
        self._discard_store = discard_store
        self._ffmpeg_path = ffmpeg_path
        self._factory = process_factory or _default_process_factory
        self._clock = clock
        self._lock = threading.RLock()
        self._is_recording = False

    @property
    def config(self) -> CameraConfig:
        """Return the manager's camera configuration."""
        return self._manager.config

    @property
    def is_recording(self) -> bool:
        """Return True while a streaming recording is in progress."""
        with self._lock:
            return self._is_recording

    # -- Public API ---------------------------------------------------------------

    def record_streaming(
        self,
        duration_seconds: float | None = None,
    ) -> RecordingResult:
        """Record one clip with no plaintext file at any point.

        Args:
            duration_seconds: Clip length; defaults to config (10 s).

        Returns:
            RecordingResult: ``SUCCESS`` with ``encrypted_path`` set
                (and ``output_path=None`` — there is no plaintext
                file) only when the store callback completed; any
                camera/encoder/store failure yields ``FAILURE`` and
                leaves nothing finalized behind.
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
        ffmpeg = self._ffmpeg_path or find_ffmpeg()
        if ffmpeg is None:
            return RecordingResult(
                status=RecordingStatus.FAILURE,
                output_path=None,
                requested_duration_seconds=duration,
                requested_fps=config.fps,
                error=(
                    "FFmpeg not found (bundled imageio-ffmpeg binary "
                    "and PATH both empty). Install during setup: "
                    "pip install imageio-ffmpeg, or install FFmpeg "
                    "for your OS. Refusing to fall back to plaintext "
                    "temporary-file recording."
                ),
                camera_index=config.camera_index,
            )
        with self._lock:
            if self._is_recording:
                return RecordingResult(
                    status=RecordingStatus.FAILURE,
                    output_path=None,
                    requested_duration_seconds=duration,
                    requested_fps=config.fps,
                    error="A streaming recording is already in progress",
                    camera_index=config.camera_index,
                )
            self._is_recording = True
        try:
            return self._record_inner(ffmpeg, duration)
        finally:
            with self._lock:
                self._is_recording = False

    # -- Internals -------------------------------------------------------------------

    def _record_inner(
        self, ffmpeg: str, duration: float
    ) -> RecordingResult:
        """Run one streaming session end to end.

        Args:
            ffmpeg: FFmpeg executable path.
            duration: Seconds to film.

        Returns:
            RecordingResult: Verified outcome.
        """
        config = self._manager.config
        counters = _RecordingCounters()
        width = height = 0
        process: _ProcessLike | None = None
        opened_here = False
        stored_path: Path | None = None
        store_box: dict[str, object] = {}
        started = self._clock()
        try:
            opened_here = self._open_manager()
            info = self._manager.info
            width = info.width if info else config.width
            height = info.height if info else config.height
            if width <= 0 or height <= 0:
                width, height = config.resolution

            command = self._ffmpeg_command(ffmpeg, width, height)
            process = self._factory(command)
            logger.info(
                "Streaming recording started (%dx%d, %.1fs requested, "
                "ffmpeg=%s)", width, height, duration, Path(ffmpeg).name,
            )
            counters.started_at = self._clock()
            stream = _FfmpegOutputStream(process)
            stream.start_stderr_thread()
            reader = threading.Thread(
                target=stream.pump, name="ffmpeg-stdout", daemon=True
            )
            reader.start()
            # Consume concurrently: the store drains the bounded queue
            # while the calling thread still writes frames.  Consuming
            # only after capture deadlocks once the queue/pipe buffers
            # fill (2 MiB+ of encoded output is common).

            def _meta_provider() -> dict[str, object]:
                elapsed_now = max(
                    0.0, self._clock() - counters.started_at
                )
                return {
                    "duration_seconds": elapsed_now,
                    "fps": (
                        counters.frames_captured / elapsed_now
                        if elapsed_now > 0
                        else 0.0
                    ),
                    "frame_count": counters.frames_captured,
                }

            def _consume() -> None:
                try:
                    store_box["path"] = self._store(
                        stream.iter_chunks(),
                        width=width,
                        height=height,
                        camera_index=config.camera_index,
                        codec="libx264",
                        container="matroska",
                        metadata_provider=_meta_provider,
                    )
                except BaseException as err:  # surfaced after join
                    store_box["error"] = err

            consumer = threading.Thread(
                target=_consume, name="vault-store", daemon=True
            )
            consumer.start()
            self._capture_loop(process, duration, counters, width, height)
            # Signal EOF to the encoder and let it flush its trailer.
            self._close_stdin(process)
            reader.join(timeout=30.0)
            exit_code = self._finish_process(process)
            consumer.join(timeout=60.0)
            if exit_code != 0:
                raise RuntimeError(
                    f"FFmpeg exited abnormally (code {exit_code}); "
                    f"tail: {stream.stderr_tail()}"
                )
            if "error" in store_box:
                raise RuntimeError(
                    f"Store callback failed: {store_box['error']}"
                ) from store_box["error"]  # type: ignore[arg-type]
            if not stream.saw_any_data:
                raise RuntimeError(
                    "FFmpeg produced no encoded output; refusing to "
                    "finalize an empty recording"
                )
            elapsed = self._clock() - counters.started_at
            actual_fps = (
                counters.frames_captured / elapsed if elapsed > 0 else 0.0
            )
            stored_path = self._finalize_store(store_box.get("path"))
            logger.info(
                "Streaming recording stored: %s (%d frames, %.1f fps "
                "actual, %.2fs)", stored_path, counters.frames_captured,
                actual_fps, elapsed,
            )
            return RecordingResult(
                status=RecordingStatus.SUCCESS,
                output_path=None,  # by design: no plaintext file exists
                requested_duration_seconds=duration,
                actual_duration_seconds=elapsed,
                width=width,
                height=height,
                requested_fps=config.fps,
                actual_fps=actual_fps,
                frames_captured=counters.frames_captured,
                codec="libx264",
                encrypted_path=Path(stored_path),
                camera_index=config.camera_index,
            )
        except KeyboardInterrupt:
            self._terminate(process)
            self._discard_staged(store_box.get("path"))
            raise
        except Exception as err:  # failure result, never fake success
            self._terminate(process)
            self._discard_staged(store_box.get("path"))
            elapsed = (
                max(0.0, self._clock() - counters.started_at)
                if counters.started_at
                else 0.0
            )
            logger.error("Streaming recording failed: %s", err)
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
                error=str(err),
                camera_index=config.camera_index,
            )
        finally:
            if opened_here:
                self._manager.close()
            if not started:
                pass  # explicit guard; started always set above

    def _finalize_store(self, stored: object) -> Path:
        """Resolve the store callback result to a final artifact Path.

        Args:
            stored: Value returned by the store callback.

        Returns:
            Path: Finalized ``.enc`` path.

        Raises:
            RuntimeError: If the store returned nothing usable or
                did not follow either supported contract.
        """
        if stored is None:
            raise RuntimeError(
                "Store callback returned no artifact (expected a "
                "Path, or metadata when commit_store is configured)"
            )
        if self._commit_store is not None:
            return Path(self._commit_store(stored))
        if isinstance(stored, Path):
            return stored
        raise RuntimeError(
            "Store callback must return a Path, got "
            f"{type(stored).__name__}; provide commit_store for "
            "two-phase (staged) stores such as VaultManager"
        )

    def _discard_staged(self, stored: object) -> None:
        """Best-effort cleanup of a staged store after failure.

        Args:
            stored: Value returned by the store callback, if any.
        """
        if stored is None or self._discard_store is None:
            return
        try:
            self._discard_store(stored)
        except Exception:  # noqa: BLE001 - cleanup must not mask errors
            logger.debug("Discard of staged recording failed", exc_info=True)

    def _capture_loop(
        self,
        process: _ProcessLike,
        duration: float,
        counters: _RecordingCounters,
        width: int,
        height: int,
    ) -> None:
        """Write raw BGR frames to FFmpeg stdin until the deadline.

        Args:
            process: Running FFmpeg process.
            duration: Seconds to film.
            counters: Updated in place.
            width: Frame width (for size validation).
            height: Frame height.
        """
        stdin = process.stdin
        if stdin is None:
            raise RuntimeError("FFmpeg stdin pipe unavailable")
        write = getattr(stdin, "write", None)
        if not callable(write):
            raise RuntimeError("FFmpeg stdin is not writable")
        deadline = counters.started_at + duration
        expected_bytes = width * height * 3
        while self._clock() < deadline:
            frame = self._manager.try_read_frame()
            if frame is None:
                counters.frames_dropped += 1
                # Avoid a hot spin if the camera stalls; a dead
                # encoder is detected via poll() below.
                time.sleep(0.01)
                continue
            raw = frame.tobytes() if hasattr(frame, "tobytes") else None
            if raw is None or len(raw) != expected_bytes:
                counters.frames_dropped += 1
                continue
            try:
                write(raw)
            except (BrokenPipeError, OSError) as err:
                raise RuntimeError(
                    f"FFmpeg stdin broke mid-recording: {err}"
                ) from err
            counters.frames_captured += 1
            if process.poll() not in (None, 0):
                raise RuntimeError(
                    f"FFmpeg exited early (code {process.poll()}) "
                    "during capture"
                )
        if counters.frames_captured == 0:
            raise RuntimeError(
                "Streaming capture produced no valid frames; "
                "camera may have stalled"
            )

    # -- Helpers ---------------------------------------------------------------------

    @staticmethod
    def _ffmpeg_command(ffmpeg: str, width: int, height: int) -> list[str]:
        """Build the FFmpeg argv: rawvideo in, H.264/Matroska out.

        Args:
            ffmpeg: Executable path.
            width: Frame width in pixels.
            height: Frame height in pixels.

        Returns:
            list[str]: Argument vector (no shell involved).
        """
        return [
            ffmpeg,
            "-y",
            "-f", "rawvideo",
            "-pix_fmt", "bgr24",
            "-s", f"{width}x{height}",
            "-r", "30",
            "-i", "-",
            "-an",
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-pix_fmt", "yuv420p",
            "-f", "matroska",
            "-",
        ]

    def _open_manager(self) -> bool:
        """Open the camera if closed.

        Returns:
            bool: True when this session opened it (must close it).
        """
        if self._manager.is_open:
            return False
        self._manager.open()
        return True

    @staticmethod
    def _close_stdin(process: _ProcessLike) -> None:
        """Close FFmpeg stdin to trigger trailer flush.

        Args:
            process: Running process.
        """
        stdin = process.stdin
        close = getattr(stdin, "close", None)
        if callable(close):
            try:
                close()
            except (BrokenPipeError, OSError):
                pass  # already gone; exit-code check reports it

    @staticmethod
    def _finish_process(process: _ProcessLike) -> int:
        """Wait for FFmpeg to exit after stdin EOF.

        Args:
            process: Process to await.

        Returns:
            int: Exit code (``-1`` on timeout kill).
        """
        try:
            return int(process.wait(timeout=30.0))
        except subprocess.TimeoutExpired:
            process.kill()
            return -1

    @staticmethod
    def _terminate(process: _ProcessLike | None) -> None:
        """Best-effort terminate of a failed/interrupted encoder.

        Args:
            process: Process to stop, or ``None``.
        """
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    process.kill()
        except (OSError, ValueError):
            logger.debug("Encoder terminate during cleanup raised", exc_info=True)


class _FfmpegOutputStream:
    """Drains FFmpeg stdout/stderr via a bounded queue.

    The pump thread reads stdout in fixed blocks into a bounded
    queue (backpressure keeps memory flat) and appends a small
    stderr tail for error reporting.  Consumers iterate blocks with
    :meth:`iter_chunks` after capture finishes, or concurrently.
    """

    def __init__(self, process: _ProcessLike) -> None:
        self._process = process
        self._queue: queue.Queue[bytes | None] = queue.Queue(
            maxsize=_QUEUE_BLOCKS
        )
        self._saw_data = False
        self._stderr_tail = ""

    @property
    def saw_any_data(self) -> bool:
        """Return True once any encoded bytes were pumped."""
        return self._saw_data

    def pump(self) -> None:
        """Read stdout to a queue. Runs on a dedicated thread.

        FFmpeg's stderr progress output is drained concurrently (see
        :meth:`pump_stderr`); an undrained stderr pipe fills its OS
        buffer and deadlocks the encoder.
        """
        stdout = self._process.stdout
        read1 = getattr(stdout, "read1", None)
        read = getattr(stdout, "read", None) if stdout is not None else None
        # read1() returns whatever a single raw read yields (no
        # fill-the-buffer blocking); fall back to read() for fakes.
        reader = read1 if callable(read1) else read
        try:
            if callable(reader):
                while True:
                    block = reader(_READ_SIZE)
                    if not block:
                        break
                    self._saw_data = True
                    self._queue.put(block)
        except (OSError, ValueError):
            logger.debug("FFmpeg stdout pump ended early", exc_info=True)
        finally:
            self.join_stderr_thread()
            self._queue.put(None)

    def pump_stderr(self) -> None:
        """Drain FFmpeg stderr into a bounded tail. Runs threaded."""
        stderr = self._process.stderr
        read = getattr(stderr, "read1", None) or getattr(stderr, "read", None)
        if not callable(read):
            return
        try:
            while True:
                block = read(4096)
                if not block:
                    break
                text = (
                    block.decode("utf-8", errors="replace")
                    if isinstance(block, (bytes, bytearray))
                    else str(block)
                )
                self._stderr_tail = (self._stderr_tail + text)[-2000:]
        except (OSError, ValueError):
            logger.debug("FFmpeg stderr pump ended early", exc_info=True)

    def start_stderr_thread(self) -> threading.Thread:
        """Start draining stderr concurrently with stdout.

        Returns:
            threading.Thread: The drain thread (daemon).
        """
        thread = threading.Thread(
            target=self.pump_stderr, name="ffmpeg-stderr", daemon=True
        )
        thread.start()
        self._stderr_thread = thread
        return thread

    def join_stderr_thread(self, timeout: float = 5.0) -> None:
        """Wait briefly for the stderr drain to finish.

        Args:
            timeout: Seconds to wait before giving up (daemon thread).
        """
        thread = getattr(self, "_stderr_thread", None)
        if thread is not None:
            thread.join(timeout=timeout)

    def iter_chunks(self) -> Iterator[bytes]:
        """Yield pumped blocks in order until the end sentinel.

        Yields:
            bytes: Encoded video blocks.
        """
        while True:
            block = self._queue.get()
            if block is None:
                return
            yield block

    def stderr_tail(self) -> str:
        """Return the last captured FFmpeg stderr text (truncated)."""
        return self._stderr_tail[-500:]

    # (stderr is drained concurrently by pump_stderr; see above.)
