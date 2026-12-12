"""Storage/indexing exception hierarchy."""

from __future__ import annotations

__all__ = [
    "DuplicateRecordingError",
    "PlaybackError",
    "RecordingNotFoundError",
    "StorageError",
    "TagNotFoundError",
]


class StorageError(RuntimeError):
    """Base exception for storage/indexing failures."""


class DuplicateRecordingError(StorageError):
    """Raised when indexing a recording_id that already exists."""


class RecordingNotFoundError(StorageError):
    """Raised when a recording id is absent from the index."""


class TagNotFoundError(StorageError):
    """Raised when a tag name does not exist."""


class PlaybackError(StorageError):
    """Raised when playback cannot start or fails authentication."""
