"""Tests for VideoRecorder with fakes and a scripted clock (no hardware).

The fake clock advances a fixed step per call, so a "10 second"
recording completes instantly while exercising the real monotonic
deadline logic.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from camera.camera_manager import CameraManager
from camera.config import CameraConfig
from camera.exceptions import CameraConfigurationError
from camera.models import RecordingStatus
from camera.video_recorder import VideoRecorder
from tests.test_camera_manager import FakeCapture, FakeFrame


class ScriptedClock:
    """Monotonic clock advancing ``step`` seconds per call."""

    def __init__(self, step: float = 1.0) -> None:
        self.now = 0.0
        self.step = step
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        current = self.now
        self.now += self.step
        return current


class FakeWriter:
    """Fake ``cv2.VideoWriter`` that materializes a file on release."""

    def __init__(
        self,
        filename: str,
        codec: int,
        fps: float,
        size: tuple[int, int],
        opened: bool = True,
        write_bytes: bool = True,
    ) -> None:
        self.filename = filename
        self.codec = codec
        self._opened = opened
        self._write_bytes = write_bytes
        self.written = 0
        self.released = False

    def isOpened(self) -> bool:
        return self._opened and not self.released

    def write(self, frame: object) -> None:
        self.written += 1

    def release(self) -> None:
        self.released = True
        if self._write_bytes:
            Path(self.filename).parent.mkdir(parents=True, exist_ok=True)
            Path(self.filename).write_bytes(b"fake-video-bytes")


def _writer_factory(opened: bool = True, write_bytes: bool = True, sink: list | None = None):
    def make(filename: str, codec: int, fps: float, size: tuple[int, int]) -> FakeWriter:
        writer = FakeWriter(filename, codec, fps, size, opened, write_bytes)
        if sink is not None:
            sink.append(writer)
        return writer

    return make


def _manager_with_fake(
    output_dir: Path, capture: FakeCapture
) -> CameraManager:
    config = CameraConfig(output_dir=output_dir, verify_frames=1)
    return CameraManager(config, capture_factory=lambda i, b: capture)


class TestSuccessfulRecording(unittest.TestCase):
    """Happy-path recording through the public interface."""

    def test_records_for_duration_with_mocked_clock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "clips"
            capture = FakeCapture(frames=[FakeFrame()])
            manager = _manager_with_fake(out_dir, capture)
            clock = ScriptedClock(step=1.0)
            writers: list[FakeWriter] = []
            recorder = VideoRecorder(
                manager, writer_factory=_writer_factory(sink=writers), clock=clock
            )
            result = recorder.record(duration_seconds=10.0)
            self.assertTrue(result.is_success, result.error)
            self.assertEqual(result.status, RecordingStatus.SUCCESS)
            assert result.output_path is not None
            self.assertTrue(result.output_path.exists())
            self.assertGreater(result.output_path.stat().st_size, 0)
            self.assertTrue(result.output_path.name.startswith("recording_"))
            self.assertGreater(result.frames_captured, 0)
            self.assertAlmostEqual(
                result.actual_duration_seconds, 10.0, delta=2.0
            )
            self.assertEqual(result.width, 1280)
            self.assertEqual(result.codec, "mp4v")
            # Manager opened by recorder must be closed afterwards.
            self.assertFalse(manager.is_open)
            self.assertTrue(writers[0].released)

    def test_output_dir_created_automatically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "deep" / "nested"
            manager = _manager_with_fake(out_dir, FakeCapture())
            recorder = VideoRecorder(
                manager,
                writer_factory=_writer_factory(),
                clock=ScriptedClock(step=0.5),
            )
            result = recorder.record(duration_seconds=4.0)
            self.assertTrue(result.is_success, result.error)
            self.assertTrue(out_dir.is_dir())

    def test_unique_filenames_never_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            first_path = out_dir / VideoRecorder._unique_output_path(out_dir).name
            first_path.write_bytes(b"existing")
            candidate = VideoRecorder._unique_output_path(out_dir)
            self.assertNotEqual(candidate, first_path)
            self.assertFalse(candidate.exists())

    def test_default_duration_from_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = _manager_with_fake(Path(tmp), FakeCapture())
            recorder = VideoRecorder(
                manager,
                writer_factory=_writer_factory(),
                clock=ScriptedClock(step=1.0),
            )
            result = recorder.record()
            self.assertEqual(result.requested_duration_seconds, 10.0)
            self.assertTrue(result.is_success, result.error)


class TestRecordingFailures(unittest.TestCase):
    """Failures must return FAILURE results, never fake success."""

    def test_writer_failure_returns_failure_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = _manager_with_fake(Path(tmp), FakeCapture())
            recorder = VideoRecorder(
                manager,
                writer_factory=_writer_factory(opened=False),
                clock=ScriptedClock(),
            )
            result = recorder.record(duration_seconds=1.0)
            self.assertEqual(result.status, RecordingStatus.FAILURE)
            self.assertIsNone(result.output_path)
            self.assertIsNotNone(result.error)
            self.assertFalse(manager.is_open)

    def test_codec_fallback_to_mjpg_uses_avi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            attempts: list[str] = []

            def flaky(filename: str, codec: int, fps: float, size) -> FakeWriter:
                attempts.append(filename)
                opened = Path(filename).suffix == ".avi"
                return FakeWriter(filename, codec, fps, size, opened=opened)

            config = CameraConfig(
                output_dir=Path(tmp),
                codec_preference=("mp4v", "MJPG"),
                verify_frames=1,
            )
            manager = CameraManager(
                config, capture_factory=lambda i, b: FakeCapture()
            )
            recorder = VideoRecorder(
                manager, writer_factory=flaky, clock=ScriptedClock(step=0.5)
            )
            result = recorder.record(duration_seconds=2.0)
            self.assertTrue(result.is_success, result.error)
            assert result.output_path is not None
            self.assertEqual(result.output_path.suffix, ".avi")
            self.assertEqual(result.codec, "MJPG")

    def test_empty_output_file_is_failure_and_cleaned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = _manager_with_fake(Path(tmp), FakeCapture())
            recorder = VideoRecorder(
                manager,
                writer_factory=_writer_factory(write_bytes=False),
                clock=ScriptedClock(step=0.5),
            )
            result = recorder.record(duration_seconds=2.0)
            self.assertEqual(result.status, RecordingStatus.FAILURE)
            self.assertEqual(list(Path(tmp).glob("recording_*")), [])

    def test_camera_unavailable_returns_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            capture = FakeCapture(opened=False)
            manager = _manager_with_fake(Path(tmp), capture)
            recorder = VideoRecorder(
                manager,
                writer_factory=_writer_factory(),
                clock=ScriptedClock(),
            )
            result = recorder.record(duration_seconds=1.0)
            self.assertEqual(result.status, RecordingStatus.FAILURE)
            self.assertIn("could not be opened", str(result.error))
            self.assertTrue(capture.released)

    def test_nonpositive_duration_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = _manager_with_fake(Path(tmp), FakeCapture())
            recorder = VideoRecorder(manager, writer_factory=_writer_factory())
            with self.assertRaises(CameraConfigurationError):
                recorder.record(duration_seconds=0)

    def test_unwritable_output_dir_returns_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "blocker"
            blocker.write_bytes(b"not a dir")
            manager = _manager_with_fake(Path(tmp), FakeCapture())
            recorder = VideoRecorder(
                manager,
                writer_factory=_writer_factory(),
                clock=ScriptedClock(),
            )
            result = recorder.record(
                duration_seconds=1.0, output_dir=blocker / "sub"
            )
            self.assertEqual(result.status, RecordingStatus.FAILURE)
            self.assertIsNotNone(result.error)

    def test_concurrent_record_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = _manager_with_fake(Path(tmp), FakeCapture())
            recorder = VideoRecorder(
                manager,
                writer_factory=_writer_factory(),
                clock=ScriptedClock(step=1.0),
            )
            recorder._is_recording = True  # simulate in-progress state
            result = recorder.record(duration_seconds=1.0)
            self.assertEqual(result.status, RecordingStatus.FAILURE)
            self.assertIn("already in progress", str(result.error))


class TestPublicInterfaceIntegration(unittest.TestCase):
    """End-to-end through camera/__init__ public API."""

    def test_import_does_not_open_hardware_and_record_works(self) -> None:
        import camera

        self.assertIn("CameraManager", camera.__all__)
        self.assertIn("VideoRecorder", camera.__all__)
        self.assertIn("CameraConfig", camera.__all__)
        self.assertIn("RecordingResult", camera.__all__)
        with tempfile.TemporaryDirectory() as tmp:
            config = camera.CameraConfig(
                output_dir=Path(tmp), verify_frames=1
            )
            manager = camera.CameraManager(
                config, capture_factory=lambda i, b: FakeCapture()
            )
            recorder = camera.VideoRecorder(
                manager,
                writer_factory=_writer_factory(),
                clock=ScriptedClock(step=0.5),
            )
            result = recorder.record(duration_seconds=2.0)
            self.assertTrue(result.is_success)
            self.assertEqual(result.camera_index, 0)


if __name__ == "__main__":
    unittest.main()
