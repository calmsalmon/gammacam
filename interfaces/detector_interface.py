"""Object detector interface for Layer 2 (AI Object Detection).

A detector identifies objects in a single frame and nothing more.  It
knows nothing about tracking, events, or output, which keeps models
trivially replaceable.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from core.data_models import DetectionResult, VideoFrame

__all__ = ["Detector"]


class Detector(ABC):
    """Common interface for all object detectors."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Return the detector's name, e.g. ``"yolo26n"``."""

    @abstractmethod
    def detect(self, frame: VideoFrame) -> DetectionResult:
        """Detect objects in a single frame.

        Args:
            frame: Normalized frame to analyze.

        Returns:
            DetectionResult: Standardized detections for the frame.
        """
