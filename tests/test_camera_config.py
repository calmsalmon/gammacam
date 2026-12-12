"""Tests for CameraConfig validation (no hardware required)."""

from __future__ import annotations

import unittest
from pathlib import Path

from camera.config import DEFAULT_CODEC_PREFERENCE, CameraConfig
from camera.exceptions import CameraConfigurationError


class TestCameraConfigDefaults(unittest.TestCase):
    """Spec defaults: 1280x720 @ 30fps, 10 seconds."""

    def test_defaults_match_spec(self) -> None:
        config = CameraConfig()
        self.assertEqual(config.camera_index, 0)
        self.assertEqual(config.resolution, (1280, 720))
        self.assertEqual(config.fps, 30.0)
        self.assertEqual(config.duration_seconds, 10.0)
        self.assertEqual(config.output_dir, Path("recordings"))
        self.assertEqual(config.codec_preference, DEFAULT_CODEC_PREFERENCE)
        self.assertTrue(config.use_directshow)

    def test_output_dir_normalized_to_path(self) -> None:
        config = CameraConfig(output_dir="some/dir")  # type: ignore[arg-type]
        self.assertIsInstance(config.output_dir, Path)
        self.assertEqual(config.output_dir, Path("some/dir"))

    def test_with_duration_copy(self) -> None:
        config = CameraConfig().with_duration(5.0)
        self.assertEqual(config.duration_seconds, 5.0)
        with self.assertRaises(CameraConfigurationError):
            CameraConfig().with_duration(0)

    def test_with_output_dir_copy(self) -> None:
        config = CameraConfig().with_output_dir(Path("elsewhere"))
        self.assertEqual(config.output_dir, Path("elsewhere"))


class TestCameraConfigValidation(unittest.TestCase):
    """Invalid values must fail fast at construction."""

    def test_negative_camera_index_rejected(self) -> None:
        with self.assertRaises(CameraConfigurationError):
            CameraConfig(camera_index=-1)

    def test_nonpositive_dimensions_rejected(self) -> None:
        with self.assertRaises(CameraConfigurationError):
            CameraConfig(width=0)
        with self.assertRaises(CameraConfigurationError):
            CameraConfig(height=-5)

    def test_nonpositive_fps_rejected(self) -> None:
        with self.assertRaises(CameraConfigurationError):
            CameraConfig(fps=0.0)

    def test_nonpositive_duration_rejected(self) -> None:
        with self.assertRaises(CameraConfigurationError):
            CameraConfig(duration_seconds=0.0)

    def test_empty_codec_preference_rejected(self) -> None:
        with self.assertRaises(CameraConfigurationError):
            CameraConfig(codec_preference=())

    def test_bad_codec_length_rejected(self) -> None:
        with self.assertRaises(CameraConfigurationError):
            CameraConfig(codec_preference=("mp4",))

    def test_zero_verify_frames_rejected(self) -> None:
        with self.assertRaises(CameraConfigurationError):
            CameraConfig(verify_frames=0)


if __name__ == "__main__":
    unittest.main()
