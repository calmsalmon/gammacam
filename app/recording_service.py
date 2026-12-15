"""RecordingService: timed encrypted recordings from live cameras.

Recording reuses the existing plaintext-free pipeline exactly:
``camera.StreamingRecorder`` (CameraManager frames -> FFmpeg ->
encoded blocks) with a two-phase vault store
(``VaultManager.store_stream(finalize=False)`` -> commit on clean
FFmpeg exit / discard on failure), so no plaintext video file is
ever created and no competing encryption is introduced.

Live preview and recording are independent: preview reads the same
CameraManager handle through LiveStreamService, while a recording
session opens its own StreamingRecorder on the same device index.
(Operating systems allow one consumer per UVC device; when a live
preview already owns the device, start the recording from the
previewed stream instead — see docs/OFFLINE_INSTALL.md. The service
reports that conflict honestly instead of failing silently.)
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.adapters.camera_adapter import FrameSourceError
from app.adapters.storage_adapter import EncryptedStorageAdapter, RecordingServiceError
from app.models import CameraConfigEntry, ConnectionKind, RecordingSession

__all__ = ["RecordingService"]


def _now_iso() -> str:
    """Return the current UTC time as ISO-8601."""
    return datetime.now(timezone.utc).isoformat()


class RecordingService:
    """Start/stop timed encrypted recording sessions per camera.

    Args:
        storage: Encrypted vault/index adapter.
        data_dir: Local data directory (for temp staging only).
    """

    def __init__(self, storage: EncryptedStorageAdapter, data_dir: object) -> None:
        self._storage = storage
        self._data_dir = data_dir
        self._sessions: dict[str, RecordingSession] = {}
        self._running: dict[str, threading.Thread] = {}
        self._lock = threading.RLock()

    def sessions(self) -> list[RecordingSession]:
        """Return all recording sessions (newest first)."""
        with self._lock:
            return sorted(
                self._sessions.values(), key=lambda s: s.started_at, reverse=True
            )

    def get_session(self, session_id: str) -> RecordingSession | None:
        """Return one session by id, if known."""
        with self._lock:
            return self._sessions.get(session_id)

    def start_recording(
        self,
        entry: CameraConfigEntry,
        duration_seconds: float,
        live_preview_active: bool = False,
    ) -> RecordingSession:
        """Start a timed encrypted recording in a worker thread.

        Args:
            entry: Camera to record from.
            duration_seconds: Clip length (must be > 0).
            live_preview_active: True when LiveStreamService already
                owns this USB device (conflict is reported, and the
                recording proceeds only for non-USB/mock sources
                that support a second consumer).

        Returns:
            RecordingSession: The running session record.

        Raises:
            RecordingServiceError: Vault locked, bad duration, or an
                unsupported camera kind for direct recording.
            ValueError: Camera is disabled.
        """
        if duration_seconds <= 0:
            raise RecordingServiceError("Recording duration must be positive")
        if not entry.enabled:
            raise ValueError(f"Camera {entry.camera_id} is disabled")
        if not self._storage.is_unlocked:
            raise RecordingServiceError(
                "Encrypted vault is locked; unlock it locally before recording"
            )
        if entry.kind is ConnectionKind.USB and live_preview_active:
            raise RecordingServiceError(
                f"USB camera {entry.camera_id} is already owned by live "
                "preview. Windows allows one consumer per UVC device: "
                "stop the preview, or record from the previewed stream "
                "via the multicam pipeline. Recording was NOT started."
            )
        if entry.kind not in (ConnectionKind.USB, ConnectionKind.MOCK):
            raise RecordingServiceError(
                f"Direct timed recording from {entry.connection_label} "
                "cameras goes through multicam.StreamManager; use "
                "`python -m multicam record` or start it after the "
                "multicam bridge is wired to the UI service."
            )
        session_id = uuid.uuid4().hex[:16]
        session = RecordingSession(
            session_id=session_id,
            camera_id=entry.camera_id,
            status="running",
            started_at=_now_iso(),
            duration_seconds=float(duration_seconds),
        )
        thread = threading.Thread(
            target=self._run_session,
            args=(entry, duration_seconds, session_id),
            daemon=True,
            name=f"record-{session_id}",
        )
        with self._lock:
            self._sessions[session_id] = session
            self._running[session_id] = thread
        thread.start()
        return session

    def _run_session(
        self, entry: CameraConfigEntry, duration_seconds: float, session_id: str
    ) -> None:
        """Worker: stream frames -> FFmpeg -> vault (two-phase commit)."""
        from pathlib import Path

        started = _now_iso()
        try:
            recording_id, error, size = self._record_blocking(
                entry, duration_seconds
            )
        except Exception as err:  # noqa: BLE001 - converted to failure session
            recording_id, error, size = "", str(err), 0
        finished = _now_iso()
        if recording_id:
            self._storage.note_recording_success(finished)
            status = "success"
        else:
            self._storage.note_recording_failure(error or "Recording failed")
            status = "failure"
        with self._lock:
            self._sessions[session_id] = RecordingSession(
                session_id=session_id,
                camera_id=entry.camera_id,
                status=status,
                started_at=started,
                finished_at=finished,
                duration_seconds=float(duration_seconds),
                recording_id=recording_id,
                error=error,
                file_size_bytes=size,
            )
            self._running.pop(session_id, None)

    def _record_blocking(
        self, entry: CameraConfigEntry, duration_seconds: float
    ) -> tuple[str, str, int]:
        """Run one StreamingRecorder session to completion.

        Returns:
            tuple[str, str, int]: (recording_id, error, file_size).
        """
        from app.adapters.camera_adapter import MockCameraAdapter
        from camera.camera_manager import CameraManager
        from camera.config import CameraConfig
        from camera.streaming_recorder import StreamingRecorder

        if entry.kind is ConnectionKind.MOCK:
            adapter_manager = _MockManager(entry, MockCameraAdapter(entry))
            manager = adapter_manager  # type: ignore[assignment]
        else:
            manager = CameraManager(
                CameraConfig(
                    camera_index=entry.device_index,
                    width=max(16, entry.width),
                    height=max(16, entry.height),
                    fps=max(1.0, entry.fps),
                    verify_frames=3,
                    output_dir=Path(self._data_dir) / "staging",  # type: ignore[operator]
                )
            )

        vault = self._require_vault()

        def _store(chunks: object, **meta: object) -> object:
            return vault.store_stream(chunks, finalize=False, **meta)  # type: ignore[attr-defined]

        recorder = StreamingRecorder(
            manager,  # type: ignore[arg-type]
            store=_store,
            commit_store=vault.commit_stream,  # type: ignore[attr-defined]
            discard_store=vault.discard_stream,  # type: ignore[attr-defined]
        )
        result = recorder.record_streaming(duration_seconds=duration_seconds)
        if not result.is_success:
            raise FrameSourceError(result.error or "Recording failed")
        # Resolve the finalized recording id from the vault listing:
        # the newest entry is this session (sessions are serialized
        # per camera by the caller storing one at a time here).
        recordings = self._storage.list_recordings()
        if not recordings:
            raise FrameSourceError("Recording stored but could not be listed")
        newest = max(recordings, key=lambda r: str(r.get("created_at", "")))
        return (
            str(newest.get("recording_id", "")),
            "",
            int(newest.get("file_size", 0)),
        )

    def _require_vault(self) -> object:
        """Return the unlocked vault behind the storage adapter."""
        vault = getattr(self._storage, "_vault", None)
        if vault is None or not self._storage.is_unlocked:
            raise RecordingServiceError(
                "Encrypted vault is locked; unlock it locally before recording"
            )
        return vault


class _MockManager:
    """CameraManager-shaped shim so mock recording reuses StreamingRecorder."""

    def __init__(self, entry: CameraConfigEntry, adapter: object) -> None:
        from camera.config import CameraConfig

        self._config = CameraConfig(
            camera_index=entry.device_index,
            width=max(16, entry.width),
            height=max(16, entry.height),
            fps=max(1.0, entry.fps),
            verify_frames=1,
        )
        self._adapter = adapter
        self._info: object | None = None
        self._stop = threading.Event()

    @property
    def config(self) -> object:
        """Return the shim camera configuration."""
        return self._config

    @property
    def info(self) -> object | None:
        """Return negotiated info after open()."""
        return self._info

    @property
    def is_open(self) -> bool:
        """Return True while the mock source is open."""
        return bool(getattr(self._adapter, "is_open", False))

    def open(self) -> object:
        """Open the mock source and report its dimensions."""
        from camera.models import CameraInfo

        self._adapter.open()  # type: ignore[attr-defined]
        self._info = CameraInfo(
            index=self._config.camera_index,
            width=self._config.width,
            height=self._config.height,
            fps=self._config.fps,
            backend="mock",
            is_available=True,
        )
        return self._info

    def close(self) -> None:
        """Close the mock source."""
        self._stop.set()
        self._adapter.close()  # type: ignore[attr-defined]

    def try_read_frame(self) -> object | None:
        """Return the next synthetic frame, or None when closed."""
        frames = self._adapter.frames(self._stop)  # type: ignore[attr-defined]
        try:
            return next(frames)
        except StopIteration:
            return None
