"""Tests for CameraManager with fake capture devices (no hardware)."""

from __future__ import annotations

import unittest

from camera.camera_manager import CameraManager
from camera.config import CameraConfig
from camera.exceptions import (
    CameraInUseError,
    CameraNotFoundError,
    FrameAcquisitionError,
)
from camera.models import CameraStatus


class FakeFrame:
    """Minimal frame payload with a numpy-like shape."""

    def __init__(self, shape: tuple[int, int, int] = (720, 1280, 3)) -> None:
        self.shape = shape

    def tobytes(self) -> bytes:
        """Return a zero-filled byte string of the frame's size."""
        count = 1
        for dim in self.shape:
            count *= dim
        return b"\x00" * count


class FakeCapture:
    """Fake ``cv2.VideoCapture`` with scripted behavior."""

    def __init__(
        self,
        opened: bool = True,
        frames: list[object] | None = None,
        width: float = 1280.0,
        height: float = 720.0,
        fps: float = 30.0,
    ) -> None:
        self._opened = opened
        self._frames = list(frames) if frames is not None else [FakeFrame()]
        self._props = {3: width, 4: height, 5: fps}
        self.released = False
        self.set_calls: list[tuple[int, float]] = []

    def isOpened(self) -> bool:
        return self._opened and not self.released

    def read(self) -> tuple[bool, object]:
        if self._frames:
            return True, self._frames.pop(0)
        return True, FakeFrame()

    def get(self, prop: int) -> float:
        return float(self._props.get(prop, 0.0))

    def set(self, prop: int, value: float) -> bool:
        self.set_calls.append((prop, value))
        self._props[prop] = value
        return True

    def release(self) -> None:
        self.released = True


def _factory(capture: FakeCapture):
    """Return a factory that always yields ``capture``."""

    def make(index: int, backend: int) -> FakeCapture:
        return capture

    return make


class TestCameraManagerLifecycle(unittest.TestCase):
    """Open/close behavior and resource safety."""

    def test_open_reports_actual_info(self) -> None:
        # Device starts at its own mode; the manager requests
        # 1280x720@30 and reports whatever the device negotiated.
        capture = FakeCapture(width=640.0, height=480.0, fps=15.0)
        manager = CameraManager(CameraConfig(), capture_factory=_factory(capture))
        info = manager.open()
        self.assertEqual((info.width, info.height), (1280, 720))
        self.assertEqual(info.fps, 30.0)
        self.assertTrue(info.is_available)
        self.assertTrue(manager.is_open)
        self.assertEqual(manager.status, CameraStatus.OPEN)
        manager.close()

    def test_double_open_raises_in_use(self) -> None:
        capture = FakeCapture()
        manager = CameraManager(CameraConfig(), capture_factory=_factory(capture))
        manager.open()
        with self.assertRaises(CameraInUseError):
            manager.open()
        manager.close()

    def test_close_is_idempotent_and_releases(self) -> None:
        capture = FakeCapture()
        manager = CameraManager(CameraConfig(), capture_factory=_factory(capture))
        manager.open()
        manager.close()
        manager.close()
        self.assertTrue(capture.released)
        self.assertFalse(manager.is_open)
        self.assertEqual(manager.status, CameraStatus.DISCONNECTED)

    def test_context_manager_releases(self) -> None:
        capture = FakeCapture()
        manager = CameraManager(CameraConfig(), capture_factory=_factory(capture))
        with manager as entered:
            self.assertIs(entered, manager)
            self.assertTrue(manager.is_open)
        self.assertTrue(capture.released)

    def test_repeated_open_close_cycles(self) -> None:
        created: list[FakeCapture] = []

        def factory(index: int, backend: int) -> FakeCapture:
            cap = FakeCapture()
            created.append(cap)
            return cap

        manager = CameraManager(CameraConfig(), capture_factory=factory)
        for _ in range(3):
            manager.open()
            manager.close()
        self.assertEqual(len(created), 3)
        self.assertTrue(all(c.released for c in created))


class TestCameraManagerFailures(unittest.TestCase):
    """Unavailable/invalid devices must fail clearly, never substitute."""

    def test_unopened_camera_raises_not_found_and_releases(self) -> None:
        capture = FakeCapture(opened=False)
        manager = CameraManager(CameraConfig(), capture_factory=_factory(capture))
        with self.assertRaises(CameraNotFoundError):
            manager.open()
        self.assertTrue(capture.released)
        self.assertFalse(manager.is_open)

    def test_no_valid_frames_raises_not_found(self) -> None:
        capture = FakeCapture(frames=[None, None, None])
        manager = CameraManager(
            CameraConfig(verify_frames=3), capture_factory=_factory(capture)
        )
        with self.assertRaises(CameraNotFoundError):
            manager.open()
        self.assertTrue(capture.released)

    def test_empty_shape_frames_rejected(self) -> None:
        empty = FakeFrame(shape=(0, 0, 3))
        capture = FakeCapture(frames=[empty, empty, empty])
        manager = CameraManager(
            CameraConfig(verify_frames=3), capture_factory=_factory(capture)
        )
        with self.assertRaises(CameraNotFoundError):
            manager.open()

    def test_read_before_open_raises(self) -> None:
        manager = CameraManager(CameraConfig(), capture_factory=_factory(FakeCapture()))
        with self.assertRaises(CameraInUseError):
            manager.read_frame()
        # try_read_frame() only swallows transient acquisition
        # failures; using it before open() is a programming error.
        with self.assertRaises(CameraInUseError):
            manager.try_read_frame()


class TestCameraManagerFrames(unittest.TestCase):
    """Frame acquisition behavior."""

    def test_read_frame_returns_payload(self) -> None:
        frame = FakeFrame()
        capture = FakeCapture(frames=[FakeFrame(), frame])
        manager = CameraManager(CameraConfig(), capture_factory=_factory(capture))
        manager.open()
        self.assertIs(manager.read_frame(), frame)
        manager.close()

    def test_invalid_frame_raises_acquisition_error(self) -> None:
        capture = FakeCapture(frames=[FakeFrame(), None])
        manager = CameraManager(
            CameraConfig(verify_frames=1), capture_factory=_factory(capture)
        )
        manager.open()
        with self.assertRaises(FrameAcquisitionError):
            manager.read_frame()
        manager.close()


class TestCameraDiscovery(unittest.TestCase):
    """Discovery probes indices without recording."""

    def test_discover_returns_only_available(self) -> None:
        def factory(index: int, backend: int) -> FakeCapture:
            if index == 1:
                return FakeCapture(opened=False)
            return FakeCapture()

        found = CameraManager.discover(range(0, 3), capture_factory=factory)
        self.assertEqual([c.index for c in found], [0, 2])

    def test_discover_empty_when_none_available(self) -> None:
        def factory(index: int, backend: int) -> FakeCapture:
            return FakeCapture(opened=False)

        self.assertEqual(CameraManager.discover(range(2), capture_factory=factory), [])


if __name__ == "__main__":
    unittest.main()
