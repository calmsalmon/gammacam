"""Frame normalization for the pipeline's second stage.

Takes raw frames from any video source and normalizes them for the
detection layer: validates payloads, applies the configured
processing resolution cap, and stamps consistent metadata.  Kept
deliberately small — heavy work belongs to the detectors.
"""

from __future__ import annotations

from config.settings import VideoSettings
from core.data_models import VideoFrame

__all__ = ["FrameProcessor"]


class FrameProcessor:
    """Validates and (optionally) resizes frames.

    Args:
        settings: Video settings controlling resolution caps.
    """

    def __init__(self, settings: VideoSettings) -> None:
        self._settings = settings

    def normalize(self, frame: VideoFrame) -> VideoFrame | None:
        """Return a normalized copy of ``frame`` or ``None`` if invalid.

        An invalid frame is one whose image payload is missing or has
        an empty shape.  Such frames are dropped gracefully so a bad
        frame never crashes the pipeline.

        Args:
            frame: Raw frame from a video source.

        Returns:
            VideoFrame | None: Normalized frame, or ``None``.
        """
        if frame is None or not frame.is_valid:
            return None
        image = frame.image
        max_w = self._settings.processing_width
        max_h = self._settings.processing_height
        shape = getattr(image, "shape", None)
        if (
            max_w > 0
            and max_h > 0
            and shape is not None
            and len(shape) >= 2
            and (int(shape[1]) > max_w or int(shape[0]) > max_h)
        ):
            resized = self._resize(image, max_w, max_h)
            height, width = int(resized.shape[0]), int(resized.shape[1])
            return VideoFrame(
                frame_id=frame.frame_id,
                image=resized,
                timestamp=frame.timestamp,
                source_name=frame.source_name,
                width=width,
                height=height,
            )
        return frame

    @staticmethod
    def _resize(image: object, max_width: int, max_height: int) -> object:
        """Resize ``image`` to fit within the given bounds (aspect-safe).

        Uses OpenCV when available; falls back to returning the image
        unchanged when OpenCV is missing (normalization is optional).

        Args:
            image: Source image array.
            max_width: Maximum allowed width in pixels.
            max_height: Maximum allowed height in pixels.

        Returns:
            object: Resized image array (or the original on failure).
        """
        try:
            import cv2
        except ImportError:
            return image
        shape = getattr(image, "shape", None)
        if shape is None or len(shape) < 2:
            return image
        height, width = int(shape[0]), int(shape[1])
        if height <= 0 or width <= 0:
            return image
        scale = min(max_width / width, max_height / height, 1.0)
        new_w = max(1, int(width * scale))
        new_h = max(1, int(height * scale))
        return cv2.resize(image, (new_w, new_h))
