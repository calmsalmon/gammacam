"""Structured data models for the camera package.

``RecordingResult`` is the primary return value of a recording
operation: the calling application reads these fields instead of
parsing console output.  ``CameraInfo`` describes a discovered or
opened camera (actual values after negotiation with the device).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

__all__ = ["CameraInfo", "CameraStatus", "RecordingResult", "RecordingStatus"]


class RecordingStatus(StrEnum):
    """Lifecycle state of a recording attempt."""

    SUCCESS = "success"
    FAILURE = "failure"


class CameraStatus(StrEnum):
    """Connection state of a camera handle."""

    DISCONNECTED = "disconnected"
    OPEN = "open"
    RECORDING = "recording"


@dataclass(frozen=True, slots=True)
class CameraInfo:
    """Description of a physical camera device.

    Attributes:
        index: Device index used to open the camera.
        width: Actual negotiated frame width in pixels.
        height: Actual negotiated frame height in pixels.
        fps: Actual negotiated frame rate (``0.0`` when unknown).
        backend: OpenCV backend name used (e.g. ``"DirectShow"``).
        is_available: Whether a valid frame was read from the device.
    """

    index: int
    width: int = 0
    height: int = 0
    fps: float = 0.0
    backend: str = ""
    is_available: bool = False


@dataclass(frozen=True, slots=True)
class RecordingResult:
    """Structured outcome of one recording operation.

    Attributes:
        status: ``SUCCESS`` only when a non-empty video file was
            verified on disk; otherwise ``FAILURE``.
        output_path: Complete path of the saved video, or ``None`` on
            failure.
        requested_duration_seconds: Duration that was asked for.
        actual_duration_seconds: Measured elapsed recording time.
        width: Actual frame width written.
        height: Actual frame height written.
        requested_fps: Configured target frame rate.
        actual_fps: Measured capture rate (frames / elapsed seconds).
        frames_captured: Number of frames written to the file.
        codec: Four-character codec actually used, when known.
        error: Human-readable failure detail, or ``None`` on success.
        camera_index: Index of the camera that was recorded from.
        encrypted_path: When the encrypted-vault integration stored
            an encrypted copy, its path; ``None`` otherwise.
    """

    status: RecordingStatus
    output_path: Path | None
    requested_duration_seconds: float
    actual_duration_seconds: float = 0.0
    width: int = 0
    height: int = 0
    requested_fps: float = 0.0
    actual_fps: float = 0.0
    frames_captured: int = 0
    codec: str = ""
    error: str | None = None
    camera_index: int = 0
    encrypted_path: Path | None = None

    @property
    def is_success(self) -> bool:
        """Return True when the recording completed and was verified.

        Streaming recordings have no plaintext ``output_path`` by
        design; their success is anchored on the stored encrypted
        artifact instead.
        """
        if self.status is not RecordingStatus.SUCCESS:
            return False
        if self.output_path is not None:
            return self.output_path.exists()
        return (
            self.encrypted_path is not None
            and self.encrypted_path.exists()
        )

    @property
    def file_size_bytes(self) -> int:
        """Return the saved file size, or 0 when unavailable."""
        if self.output_path is None:
            return 0
        try:
            return self.output_path.stat().st_size
        except OSError:
            return 0


@dataclass(slots=True)
class _RecordingCounters:
    """Mutable counters used while a recording is in progress."""

    frames_captured: int = 0
    frames_dropped: int = 0
    started_at: float = 0.0


__all__ += ["_RecordingCounters"]
