"""Camera exception hierarchy.

All camera-related failures derive from :class:`CameraError` so the
calling application can catch one base type, while still being able
to distinguish connection problems, writer problems, and invalid
configuration when it needs to.
"""

from __future__ import annotations

__all__ = [
    "CameraConfigurationError",
    "CameraError",
    "CameraInUseError",
    "CameraNotFoundError",
    "FrameAcquisitionError",
    "RecordingError",
    "VideoWriterError",
]


class CameraError(RuntimeError):
    """Base exception for all camera module failures."""


class CameraConfigurationError(CameraError, ValueError):
    """Raised when a :class:`~camera.config.CameraConfig` is invalid."""


class CameraNotFoundError(CameraError):
    """Raised when the requested camera index does not exist or
    produces no valid frames.  The module never silently substitutes
    a different camera.
    """


class CameraInUseError(CameraError):
    """Raised when the camera is already open or recording."""


class FrameAcquisitionError(CameraError):
    """Raised when frames cannot be read from an open camera."""


class VideoWriterError(CameraError):
    """Raised when no usable video codec/writer can be created."""


class RecordingError(CameraError):
    """Raised when a recording cannot start or complete safely."""
