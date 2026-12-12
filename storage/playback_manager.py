"""Direct playback of encrypted recordings (no plaintext extraction).

Authenticated plaintext blocks from
:meth:`EncryptionManager.decrypt_iter` are piped into an FFmpeg
decoder subprocess that emits raw BGR frames on stdout; frames are
shown in an OpenCV window (or delivered to an injected sink).  The
``.enc`` file is opened read-only and never modified, and no
decrypted file is created anywhere.

Playback runs on a worker thread (decode is blocking I/O); call
:meth:`PlaybackManager.stop` from any thread.  A recording counts as
successfully played only when the completion marker verified during
streaming — authentication failure mid-stream aborts playback and is
reported in the status message.
"""

from __future__ import annotations

import logging
import re
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

from security.encryption_manager import EncryptionManager
from security.exceptions import IntegrityError
from security.vault_manager import VaultManager
from storage.database_manager import DatabaseManager
from storage.exceptions import PlaybackError, RecordingNotFoundError
from storage.models import IndexedRecording, PlaybackStatus

__all__ = ["FrameSink", "PlaybackManager"]

logger = logging.getLogger(__name__)

FrameSink = Callable[[object], None]
_DECODE_READ = 1024 * 1024
_VIDEO_SIZE_RE = re.compile(r"Video:.*?(\d{2,5})x(\d{2,5})(?:\s|,)")


def probe_encrypted_dimensions(
    owner: object, source: Path, master_key: bytes, ffmpeg: str
) -> tuple[int, int]:
    """Probe an encrypted recording's dimensions without plaintext files.

    Decrypts authenticated blocks into FFmpeg's stdin and parses the
    ``WxH`` on its ``Stream`` line from stderr.

    Args:
        owner: Object exposing ``_encryption`` and optionally
            ``_vault_config_id()`` (a PlaybackManager or adapter).
        source: Encrypted ``.enc`` path.
        master_key: Vault master key.
        ffmpeg: FFmpeg executable path.

    Returns:
        tuple[int, int]: ``(width, height)`` or ``(0, 0)``.
    """
    encryption = getattr(owner, "_encryption", None)
    if encryption is None:
        encryption = getattr(owner, "_vault", None)
        encryption = getattr(encryption, "encryption_manager", None)
    if encryption is None or not source.exists():
        return (0, 0)
    config_id_fn = getattr(owner, "_vault_config_id", None)
    expected = config_id_fn() if callable(config_id_fn) else None
    try:
        process = subprocess.Popen(
            [ffmpeg, "-hide_banner", "-i", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except OSError:
        return (0, 0)
    assert process.stdin is not None and process.stderr is not None

    def _feed() -> None:
        try:
            for block in encryption.decrypt_iter(
                source, master_key, expected_vault_id=expected
            ):
                process.stdin.write(block)  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001 - probe best-effort
            pass
        finally:
            try:
                process.stdin.close()  # type: ignore[union-attr]
            except OSError:
                pass

    thread = threading.Thread(target=_feed, daemon=True)
    thread.start()
    try:
        assert process.stderr is not None
        err = process.stderr.read() or b""
        process.wait(timeout=30.0)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        process.kill()
        return (0, 0)
    thread.join(timeout=5.0)
    match = _VIDEO_SIZE_RE.search(err.decode("utf-8", errors="ignore"))  # type: ignore[union-attr]
    if match is None:
        return (0, 0)
    return int(match.group(1)), int(match.group(2))


class PlaybackManager:
    """Plays vault recordings from their encrypted files, in memory.

    Args:
        vault: Unlocked vault manager (key source + file location).
        db: Initialized index database.
        frame_sink: Optional frame consumer (tests/headless).  When
            ``None``, frames are shown in an OpenCV window.
        ffmpeg_path: Explicit FFmpeg executable override; defaults
            to :func:`camera.streaming_recorder.find_ffmpeg`.
    """

    def __init__(
        self,
        vault: VaultManager,
        db: DatabaseManager,
        frame_sink: FrameSink | None = None,
        ffmpeg_path: str | None = None,
    ) -> None:
        self._vault = vault
        self._db = db
        self._encryption: EncryptionManager = vault.encryption_manager
        self._frame_sink = frame_sink
        self._ffmpeg_path = ffmpeg_path
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = PlaybackStatus()
        self._process: subprocess.Popen[bytes] | None = None
        # Set by _feed_decoder for the status snapshot / error surfacing.
        self._last_chunks: int = 0
        self._feed_error: IntegrityError | None = None

    # -- Public API ---------------------------------------------------------------

    def play(self, recording_id: str) -> PlaybackStatus:
        """Start playing a recording by id (background thread).

        Args:
            recording_id: Full or prefix id from the index.

        Returns:
            PlaybackStatus: Status snapshot right after starting.

        Raises:
            RecordingNotFoundError: If the id is not indexed.
            PlaybackError: If the vault is locked, the file is
                missing, FFmpeg is unavailable, or playback is
                already running.
        """
        record = self._db.get_recording(recording_id)
        if record is None:
            raise RecordingNotFoundError(
                f"No indexed recording matches {recording_id!r}"
            )
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise PlaybackError("Playback is already in progress")
            source = self._vault.vault_dir / record.storage_path
            if not source.exists():
                # Fall back to the canonical recordings/ name.
                source = self._vault.recording_path(record.recording_id)
            master_key = self._vault.require_master_key()
            ffmpeg = self._ffmpeg_path or self._find_ffmpeg()
            if ffmpeg is None:
                raise PlaybackError(
                    "FFmpeg not found (bundled imageio-ffmpeg and "
                    "PATH empty); cannot decode for playback. "
                    "Install during setup: pip install imageio-ffmpeg"
                )
            self._stop.clear()
            self._feed_error = None
            self._last_chunks = 0
            self._status = PlaybackStatus(
                is_playing=True,
                recording_id=record.recording_id,
                message="starting",
            )
            self._thread = threading.Thread(
                target=self._play_loop,
                args=(record, source, master_key, ffmpeg),
                name="vault-playback",
                daemon=True,
            )
            self._thread.start()
            return self._status

    def stop(self) -> None:
        """Stop playback (idempotent)."""
        self._stop.set()
        process = self._process
        if process is not None and process.poll() is None:
            process.terminate()

    def wait(self, timeout: float | None = None) -> PlaybackStatus:
        """Wait for the playback thread to finish.

        Args:
            timeout: Seconds to wait (``None`` = forever).

        Returns:
            PlaybackStatus: Final status.
        """
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
        return self.status

    @property
    def status(self) -> PlaybackStatus:
        """Return the current playback status snapshot."""
        with self._lock:
            return self._status

    def metadata(self, recording_id: str) -> IndexedRecording:
        """Return index metadata for a recording without playing it.

        Args:
            recording_id: Full or prefix id.

        Returns:
            IndexedRecording: The indexed row.

        Raises:
            RecordingNotFoundError: If not indexed.
        """
        record = self._db.get_recording(recording_id)
        if record is None:
            raise RecordingNotFoundError(
                f"No indexed recording matches {recording_id!r}"
            )
        return record

    # -- Internals -------------------------------------------------------------------

    @staticmethod
    def _find_ffmpeg() -> str | None:
        """Locate FFmpeg (bundled imageio binary, then PATH)."""
        from camera.streaming_recorder import find_ffmpeg

        return find_ffmpeg()

    def _play_loop(
        self,
        record: IndexedRecording,
        source: Path,
        master_key: bytes,
        ffmpeg: str,
    ) -> None:
        """Stream-decrypt → decode → display loop (worker thread).

        Args:
            record: Indexed recording being played.
            source: Encrypted file path.
            master_key: Vault master key copy.
            ffmpeg: FFmpeg executable.
        """
        frames_shown = 0
        chunks_ok = 0
        message = "playing"
        try:
            process = subprocess.Popen(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error",
                    "-i", "-", "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self._process = process
            blocks = self._encryption.decrypt_iter(
                source,
                master_key,
                expected_vault_id=self._vault_config_id(),
            )
            feeder = threading.Thread(
                target=self._feed_decoder,
                args=(process, blocks),
                name="playback-feeder",
                daemon=True,
            )
            feeder.start()
            width, height = self._frame_dimensions(record)
            frames_shown = self._consume_frames(
                process, record, width, height
            )
            feeder.join(timeout=10.0)
            if self._feed_error is not None:
                raise self._feed_error
            if self._stop.is_set():
                message = "stopped by user"
            elif process.poll() not in (0, None):
                message = f"decoder exited abnormally (code {process.poll()})"
            else:
                message = "completed"
            chunks_ok = self._last_chunks
        except IntegrityError as err:
            message = f"authentication failed: {err}"
            logger.error("Playback authentication failure: %s", err)
        except (OSError, ValueError) as err:
            message = f"playback error: {err}"
            logger.error("Playback error: %s", err)
        finally:
            if self._process is not None and self._process.poll() is None:
                self._process.terminate()
            self._set_status(
                is_playing=False,
                recording_id=record.recording_id,
                frames_shown=frames_shown,
                authenticated_chunks=chunks_ok,
                message=message,
            )
            logger.info(
                "Playback %s finished: %s (%d frames, %d chunks verified)",
                record.recording_id[:12], message, frames_shown, chunks_ok,
            )

    def _feed_decoder(
        self,
        process: subprocess.Popen[bytes],
        blocks: object,
    ) -> None:
        """Write verified plaintext blocks into the decoder stdin.

        Args:
            process: Decoder process.
            blocks: Iterator of authenticated plaintext blocks.
        """
        stdin = process.stdin
        assert stdin is not None
        chunks = 0
        try:
            for block in blocks:  # type: ignore[union-attr]
                if self._stop.is_set():
                    break
                stdin.write(block)
                chunks += 1
        except IntegrityError as err:
            self._feed_error = err
        except (BrokenPipeError, OSError):
            pass  # decoder gone; finish check reports the outcome
        finally:
            self._last_chunks = chunks
            try:
                stdin.close()
            except (BrokenPipeError, OSError):
                pass

    def _frame_dimensions(
        self, record: IndexedRecording
    ) -> tuple[int, int]:
        """Resolve frame width/height from the vault metadata sidecar.

        Args:
            record: Indexed recording.

        Returns:
            tuple[int, int]: ``(width, height)`` or ``(0, 0)``.
        """
        for meta in self._vault.list_recordings():
            if meta.recording_id == record.recording_id:
                if meta.width > 0 and meta.height > 0:
                    return meta.width, meta.height
                return self._probe_dimensions(record)
        return 0, 0

    def _probe_dimensions(
        self, record: IndexedRecording
    ) -> tuple[int, int]:
        """Probe dimensions of an encrypted recording via FFmpeg stderr."""
        ffmpeg = self._ffmpeg_path or self._find_ffmpeg()
        if ffmpeg is None:
            return (0, 0)
        try:
            master_key = self._vault.require_master_key()
        except Exception:  # noqa: BLE001 - dimensions unavailable
            return (0, 0)
        source = self._vault.vault_dir / record.storage_path
        if not source.exists():
            source = self._vault.recording_path(record.recording_id)
        return probe_encrypted_dimensions(self, source, master_key, ffmpeg)

    def _consume_frames(
        self,
        process: subprocess.Popen[bytes],
        record: IndexedRecording,
        width: int,
        height: int,
    ) -> int:
        """Decode raw frames from stdout and hand them to the sink.

        Args:
            process: Decoder process.
            record: Recording metadata (for status).
            width: Frame width (0 = deliver raw blocks).
            height: Frame height.

        Returns:
            int: Number of frames delivered.
        """
        stdout = process.stdout
        assert stdout is not None
        frame_bytes = width * height * 3 if (width and height) else 0
        shown = 0
        import numpy as np

        while not self._stop.is_set():
            if frame_bytes > 0:
                raw = stdout.read(frame_bytes)
                if len(raw) < frame_bytes:
                    break
                frame = np.frombuffer(raw, dtype=np.uint8).reshape(
                    height, width, 3
                )
            else:
                block = stdout.read(_DECODE_READ)
                if not block:
                    break
                frame = block
            self._deliver(frame)
            shown += 1
            self._set_status(
                is_playing=True,
                recording_id=record.recording_id,
                frames_shown=shown,
                authenticated_chunks=self._last_chunks,
                message="playing",
            )
        return shown

    def _deliver(self, frame: object) -> None:
        """Deliver one frame to the sink or the OpenCV window.

        Args:
            frame: Decoded frame (ndarray) or raw block.
        """
        if self._frame_sink is not None:
            try:
                self._frame_sink(frame)
            except Exception:  # noqa: BLE001 - sink failure must not kill playback
                logger.debug("playback frame sink raised", exc_info=True)
            return
        try:
            import cv2
        except ImportError:
            return
        cv2.imshow("vault playback (q to stop)", frame)  # type: ignore[arg-type]
        if cv2.waitKey(1) & 0xFF == ord("q"):
            self._stop.set()

    def _set_status(self, **kwargs: object) -> None:
        """Replace the status snapshot.

        Args:
            kwargs: PlaybackStatus field values.
        """
        with self._lock:
            self._status = PlaybackStatus(**kwargs)  # type: ignore[arg-type]

    def _vault_config_id(self) -> str | None:
        """Return the unlocked vault's id for header binding checks."""
        config = getattr(self._vault, "_config", None)
        return config.vault_id if config is not None else None
