"""Primary YOLO detector for Layer 2 (AI Object Detection).

Loads local Ultralytics weights (``yolo26n.pt`` by default) and runs
inference entirely offline.  The detector never downloads weights at
runtime: if the weights file is missing it raises
:class:`ModelNotFoundError` immediately.  If Ultralytics is not
installed, importing/instantiating this class raises
:class:`UltralyticsUnavailableError` with installation guidance
rather than silently substituting another model.

Model replacement: pass a different weights path, or supply your own
model object with a compatible ``predict``/``__call__`` API via the
``model`` constructor argument — the rest of the pipeline is
unaffected because everything goes through the :class:`Detector`
interface.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Protocol

from core.data_models import BoundingBox, Detection, DetectionResult, VideoFrame
from interfaces.detector_interface import Detector

__all__ = ["ModelNotFoundError", "UltralyticsUnavailableError", "YoloDetector"]


class ModelNotFoundError(FileNotFoundError):
    """Raised when configured model weights are missing locally."""


class UltralyticsUnavailableError(RuntimeError):
    """Raised when the Ultralytics package is not installed."""


class _YoloLikeModel(Protocol):
    """Structural type for an Ultralytics-style model."""

    def predict(self, source: object, **kwargs: object) -> object:
        """Run prediction and return results."""


class YoloDetector(Detector):
    """YOLO-based object detector (primary model: YOLO26n).

    Args:
        model_path: Local weights file.  Must exist; nothing is ever
            downloaded.
        confidence: Minimum detection confidence.
        device: ``"cpu"``, ``"cuda"``, or ``"auto"``.
        image_size: Model input size in pixels.
        model_name: Label attached to produced detections.
        model: Optional pre-built model object (dependency injection
            for tests or alternative YOLO-compatible backends).
    """

    def __init__(
        self,
        model_path: Path,
        confidence: float = 0.35,
        device: str = "auto",
        image_size: int = 640,
        model_name: str = "yolo26n",
        model: _YoloLikeModel | None = None,
    ) -> None:
        self._model_path = Path(model_path)
        self._confidence = float(confidence)
        self._device = device
        self._image_size = int(image_size)
        self._model_name = model_name
        if model is not None:
            self._model: _YoloLikeModel = model
        else:
            self._model = self._load_model()

    @property
    def model_name(self) -> str:
        """Return the detector label."""
        return self._model_name

    @property
    def model_path(self) -> Path:
        """Return the configured weights path."""
        return self._model_path

    def _load_model(self) -> _YoloLikeModel:
        """Load Ultralytics weights from the local file only.

        Returns:
            _YoloLikeModel: The loaded model.

        Raises:
            ModelNotFoundError: If the weights file is missing.
            UltralyticsUnavailableError: If Ultralytics is absent.
        """
        if not self._model_path.exists():
            raise ModelNotFoundError(
                f"Model weights not found: {self._model_path}. "
                "Download the weights separately during setup "
                "(see README.md) and place them at this path. "
                "This application performs offline inference only "
                "and never downloads models at runtime."
            )
        try:
            from ultralytics import YOLO
        except ImportError as err:
            raise UltralyticsUnavailableError(
                "The 'ultralytics' package is not installed. "
                "Install it during setup with: pip install ultralytics"
            ) from err
        return YOLO(str(self._model_path))  # type: ignore[return-value]

    def detect(self, frame: VideoFrame) -> DetectionResult:
        """Run YOLO inference on one frame.

        Args:
            frame: Normalized frame to analyze.

        Returns:
            DetectionResult: Detections with standardized structure.
        """
        started = time.perf_counter()
        device = None if self._device == "auto" else self._device
        predict = getattr(self._model, "predict", None)
        if callable(predict):
            results = predict(
                frame.image,
                conf=self._confidence,
                imgsz=self._image_size,
                device=device,
                verbose=False,
            )
        else:
            results = self._model(  # type: ignore[operator]
                frame.image,
                conf=self._confidence,
                imgsz=self._image_size,
                device=device,
                verbose=False,
            )
        detections = self._parse_results(results, frame.frame_id)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return DetectionResult(
            frame_id=frame.frame_id,
            detections=tuple(detections),
            inference_ms=elapsed_ms,
            model_name=self._model_name,
        )

    def _parse_results(
        self, results: object, frame_id: int
    ) -> list[Detection]:
        """Convert Ultralytics results into standardized detections.

        Args:
            results: Object returned by ``model.predict``.
            frame_id: Frame identifier to attach.

        Returns:
            list[Detection]: Parsed detections.
        """
        detections: list[Detection] = []
        try:
            result_list = list(results)  # type: ignore[arg-type]
        except TypeError:
            result_list = [results]
        for result in result_list:
            boxes = getattr(result, "boxes", None)
            names = getattr(result, "names", {}) or {}
            if boxes is None:
                continue
            confs = getattr(boxes, "conf", None)
            classes = getattr(boxes, "cls", None)
            xyxy = getattr(boxes, "xyxy", None)
            if confs is None or classes is None or xyxy is None:
                continue
            for index, coords in enumerate(xyxy):
                class_id = int(classes[index])
                class_name = str(names.get(class_id, class_id))
                detections.append(
                    Detection(
                        class_id=class_id,
                        class_name=class_name,
                        confidence=float(confs[index]),
                        bbox=BoundingBox(
                            x_min=float(coords[0]),
                            y_min=float(coords[1]),
                            x_max=float(coords[2]),
                            y_max=float(coords[3]),
                        ),
                        frame_id=frame_id,
                        source_model=self._model_name,
                    )
                )
        return detections
