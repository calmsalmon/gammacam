"""Custom package detector for Layer 2 (AI Object Detection).

The stock YOLO26n model has no dedicated package class, so package
recognition is delegated to a separately configurable, custom-trained
model.  This detector reuses the exact same :class:`Detector`
interface and result structures as the primary detector, so the
pipeline treats both uniformly.

When no package model is configured, :meth:`detect` returns an empty
result — the system never pretends generic detection reliably
recognizes every package.
"""

from __future__ import annotations

from core.data_models import DetectionResult, VideoFrame
from detection.yolo_detector import YoloDetector
from interfaces.detector_interface import Detector

__all__ = ["PackageDetector"]


class PackageDetector(Detector):
    """Detector for delivery packages using a dedicated custom model.

    Args:
        detector: An underlying detector implementation (typically a
            :class:`YoloDetector` bound to the package weights), or
            ``None`` when no package model is configured.
    """

    def __init__(self, detector: Detector | None = None) -> None:
        self._detector = detector

    @property
    def model_name(self) -> str:
        """Return the package detector label."""
        if self._detector is None:
            return "package_detector(disabled)"
        return f"package_detector({self._detector.model_name})"

    @property
    def is_enabled(self) -> bool:
        """Return True when a package model is configured."""
        return self._detector is not None

    def detect(self, frame: VideoFrame) -> DetectionResult:
        """Detect packages in a frame, or return an empty result.

        Args:
            frame: Normalized frame to analyze.

        Returns:
            DetectionResult: Package detections, or empty when no
                package model is configured.
        """
        if self._detector is None:
            return DetectionResult(
                frame_id=frame.frame_id,
                detections=(),
                inference_ms=0.0,
                model_name=self.model_name,
            )
        return self._detector.detect(frame)
