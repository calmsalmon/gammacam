"""File-based video source for Layer 1 (Video Input).

Reads frames from a prerecorded video file via OpenCV.  OpenCV is
imported lazily so importing this module never requires it (tests can
exercise the rest of the pipeline without a camera stack installed).
"""

from __future__ import annotations

from pathlib import Path

from core.data_models import VideoFrame
from interfaces.video_source_interface import VideoSource

__all__ = ["FileVideoSource", "VideoSourceError"]


class VideoSourceError(RuntimeError):
    """Raised when a video file cannot be opened or read."""


class FileVideoSource(VideoSource):
    """Video source backed by a prerecorded video file.

    Args:
        path: Path to the video file.
        source_name: Name attached to produced frames.
    """

    def __init__(self, path: Path, source_name: str = "file") -> None:
        self._path = Path(path)
        self._source_name = source_name
        self._capture: object | None = None
        self._frame_id = 0

    @property
    def path(self) -> Path:
        """Return the video file path."""
        return self._path

    def start(self) -> None:
        """Open the video file for reading.

        Raises:
            VideoSourceError: If the file does not exist or OpenCV is
                unavailable or cannot open it.  The application never
                falls back to a webcam device.
        """
        if not self._path.exists():
            raise VideoSourceError(f"Video file not found: {self._path}")
        import cv2  # local import: optional dependency

        capture = cv2.VideoCapture(str(self._path))
        if not capture.isOpened():
            raise VideoSourceError(f"Could not open video file: {self._path}")
        self._capture = capture

    def read(self) -> VideoFrame | None:
        """Return the next frame, or ``None`` at end of file."""
        if self._capture is None:
            return None
        ok, image = self._capture.read()
        if not ok or image is None:
            return None
        self._frame_id += 1
        height, width = int(image.shape[0]), int(image.shape[1])
        return VideoFrame(
            frame_id=self._frame_id,
            image=image,
            source_name=self._source_name,
            width=width,
            height=height,
        )

    def stop(self) -> None:
        """Release the underlying video capture."""
        if self._capture is not None:
            release = getattr(self._capture, "release", None)
            if callable(release):
                release()
            self._capture = None

    def is_open(self) -> bool:
        """Return whether the video file is currently open."""
        return self._capture is not None
