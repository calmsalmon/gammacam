"""Multi-camera exception hierarchy."""

from __future__ import annotations

__all__ = [
    "CameraNotRegisteredError",
    "DuplicateCameraError",
    "MultiCamError",
    "StreamError",
    "TransportError",
]


class MultiCamError(RuntimeError):
    """Base exception for multi-camera failures."""


class DuplicateCameraError(MultiCamError):
    """Raised when registering a device key that already exists."""


class CameraNotRegisteredError(MultiCamError):
    """Raised when operating on an unknown camera id."""


class TransportError(MultiCamError):
    """Raised when a transport connection or transfer fails."""


class StreamError(MultiCamError):
    """Raised when stream lifecycle operations fail."""
