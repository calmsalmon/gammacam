"""Tests for Layer 2 detectors.

Covers: missing-model handling, result formatting with a fake
Ultralytics-like backend, confidence/type correctness, package
detector disabled behavior, and the standardized result structure.
No real weights or GPU are required.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from core.data_models import VideoFrame
from detection.package_detector import PackageDetector
from detection.yolo_detector import ModelNotFoundError, YoloDetector


class _FakeWeights:
    """Minimal Ultralytics-style results container."""

    def __init__(self) -> None:
        self.names = {0: "person", 2: "car", 24: "backpack"}
        self.boxes = SimpleNamespace(
            conf=[0.91, 0.55, 0.77],
            cls=[0, 2, 24],
            xyxy=[
                [10.0, 20.0, 110.0, 220.0],
                [200.0, 300.0, 260.0, 340.0],
                [50.0, 50.0, 90.0, 130.0],
            ],
        )


class _FakeModel:
    """Stand-in for an Ultralytics model object."""

    def predict(self, source: object, **kwargs: object) -> list[_FakeWeights]:
        return [_FakeWeights()]


def _frame() -> VideoFrame:
    return VideoFrame(
        frame_id=7,
        image=np.zeros((480, 640, 3), dtype=np.uint8),
        source_name="test",
        width=640,
        height=480,
    )


class TestYoloDetector(unittest.TestCase):
    """YOLO detector behavior with injected backends."""

    def test_missing_model_raises_clear_error(self) -> None:
        missing = Path("does/not/exist/yolo26n.pt")
        with self.assertRaises(ModelNotFoundError) as ctx:
            YoloDetector(missing)
        self.assertIn("never downloads", str(ctx.exception))

    def test_result_formatting_with_fake_backend(self) -> None:
        detector = YoloDetector(
            Path("unused.pt"), model=_FakeModel(), model_name="fake"
        )
        result = detector.detect(_frame())
        self.assertEqual(result.frame_id, 7)
        self.assertEqual(result.model_name, "fake")
        self.assertEqual(result.count, 3)
        person = result.detections[0]
        self.assertEqual(person.class_name, "person")
        self.assertEqual(person.class_id, 0)
        self.assertAlmostEqual(person.confidence, 0.91)
        self.assertEqual(person.bbox.x_min, 10.0)
        self.assertEqual(person.bbox.x_max, 110.0)
        self.assertEqual(person.frame_id, 7)
        self.assertIsNone(person.track_id)

    def test_confidence_passed_to_model(self) -> None:
        captured: dict[str, object] = {}

        class CapturingModel:
            def predict(self, source: object, **kwargs: object) -> list:
                captured.update(kwargs)
                return []

        detector = YoloDetector(
            Path("unused.pt"), confidence=0.42, model=CapturingModel()
        )
        detector.detect(_frame())
        self.assertEqual(captured.get("conf"), 0.42)
        self.assertFalse(captured.get("verbose"))

    def test_empty_results(self) -> None:
        class EmptyModel:
            def predict(self, source: object, **kwargs: object) -> list:
                return []

        detector = YoloDetector(Path("unused.pt"), model=EmptyModel())
        result = detector.detect(_frame())
        self.assertTrue(result.is_empty)
        self.assertEqual(result.count, 0)


class TestPackageDetector(unittest.TestCase):
    """Package detector delegates or stays silent when unconfigured."""

    def test_disabled_package_detector_returns_empty(self) -> None:
        detector = PackageDetector()
        self.assertFalse(detector.is_enabled)
        result = detector.detect(_frame())
        self.assertTrue(result.is_empty)
        self.assertEqual(result.frame_id, 7)

    def test_enabled_package_detector_delegates(self) -> None:
        inner = YoloDetector(
            Path("unused.pt"), model=_FakeModel(), model_name="pkg"
        )
        detector = PackageDetector(inner)
        self.assertTrue(detector.is_enabled)
        result = detector.detect(_frame())
        self.assertEqual(result.count, 3)
        self.assertIn("package_detector", detector.model_name)


if __name__ == "__main__":
    unittest.main()
