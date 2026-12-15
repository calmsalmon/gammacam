"""Video source interface for Layer 1 (Video Input).

Every video source implements the same small interface so the rest of
the pipeline never needs to know whether frames came from a file, a
live queue, or a future RTSP/IP camera.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from core.data_models import VideoFrame

__all__ = ["VideoSource"]


class VideoSource(ABC):
    """Common interface for all video input sources."""

    @abstractmethod
    def start(self) -> None:
        """Open the source and prepare it for reading."""

    @abstractmethod
    def read(self) -> VideoFrame | None:
        """Return the next frame, or ``None`` when none is available.

        Returns:
            VideoFrame | None: The next frame, or ``None`` at end of
                stream / when the queue is momentarily empty.
        """

    @abstractmethod
    def stop(self) -> None:
        """Release all resources held by the source."""

    @abstractmethod
    def is_open(self) -> bool:
        """Return whether the source is currently open."""
