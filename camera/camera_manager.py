"""Camera discovery, connection, and frame acquisition.

``CameraManager`` owns exactly one OpenCV capture handle.  It opens
the explicitly configured device index (DirectShow on Windows by
default), verifies that valid frames arrive, reports the *actual*
negotiated resolution/framerate, and releases the handle exactly
once.  It never silently substitutes a different camera.

OpenCV is imported lazily and the capture factory is injectable, so
this module imports cleanly without OpenCV installed and is fully
testable with fakes.  Access is synchronous (the calling thread
reads frames); no background threads are created here beyond what a
caller explicitly chooses.
"""

from __future__ import annotations

import logging
import platform
import threading
from collections.abc import Callable
from typing import Protocol

from camera.config import CameraConfig
from camera.exceptions import (
    CameraError,
    CameraInUseError,
    CameraNotFoundError,
    FrameAcquisitionError,
)
from camera.models import CameraInfo, CameraStatus

__all__ = ["CameraManager"]

logger = logging.getLogger(__name__)


class _CaptureLike(Protocol):
    """Structural subset of ``cv2.VideoCapture`` used by the manager."""

    def isOpened(self) -> bool:
        """Return whether the device is open."""

    def read(self) -> tuple[bool, object]:
        """Return ``(ok, frame)`` for the next frame."""

    def get(self, prop: int) -> float:
        """Return a numeric capture property."""

    def set(self, prop: int, value: float) -> bool:
        """Set a numeric capture property."""

    def release(self) -> None:
        """Release the device."""


# Factory signature: (index, backend) -> capture-like object.
CaptureFactory = Callable[[int, int], _CaptureLike]


def _default_capture_factory(index: int, backend: int) -> _CaptureLike:
    """Open a real camera with OpenCV (lazy import).

    Args:
        index: Device index.
        backend: OpenCV backend constant (e.g. ``cv2.CAP_DSHOW``).

    Returns:
        _CaptureLike: The opened capture handle.

    Raises:
        CameraNotFoundError: If OpenCV is not installed.
    """
    try:
        import cv2
    except ImportError as err:
        raise CameraNotFoundError(
            "OpenCV is not installed; run: pip install opencv-python"
        ) from err
    return cv2.VideoCapture(index, backend)  # type: ignore[return-value]


class CameraManager:
    """Owns one camera connection and its frame stream.

    Args:
        config: Camera settings (index, requested resolution/fps).
        capture_factory: Injectable factory for tests; defaults to
            real OpenCV.
    """

    def __init__(
        self,
        config: CameraConfig,
        capture_factory: CaptureFactory | None = None,
    ) -> None:
        self._config = config
        self._factory = capture_factory or _default_capture_factory
        self._capture: _CaptureLike | None = None
        self._info: CameraInfo | None = None
        self._lock = threading.RLock()

    # -- Introspection ---------------------------------------------------------

    @property
    def config(self) -> CameraConfig:
        """Return the configuration this manager was built with."""
        return self._config

    @property
    def status(self) -> CameraStatus:
        """Return the current connection state."""
        with self._lock:
            if self._capture is None:
                return CameraStatus.DISCONNECTED
            return CameraStatus.OPEN

    @property
    def is_open(self) -> bool:
        """Return True when the camera handle is open."""
        return self._capture is not None

    @property
    def info(self) -> CameraInfo | None:
        """Return the negotiated device info, or None when closed."""
        with self._lock:
            return self._info

    # -- Lifecycle -------------------------------------------------------------

    def open(self) -> CameraInfo:
        """Connect to the configured camera and verify frames flow.

        The requested resolution/framerate are applied *before*
        verification; the returned :class:`CameraInfo` reports what
        the device actually negotiated.

        Returns:
            CameraInfo: Actual device capabilities.

        Raises:
            CameraInUseError: If this manager already owns a handle.
            CameraNotFoundError: If the index cannot be opened or
                produces no valid frames.
        """
        with self._lock:
            if self._capture is not None:
                raise CameraInUseError(
                    "Camera already open for index "
                    f"{self._config.camera_index}; call close() first"
                )
            backend, backend_name = self._backend()
            logger.info(
                "Connecting to camera index %d via %s ...",
                self._config.camera_index, backend_name,
            )
            capture = self._factory(self._config.camera_index, backend)
            try:
                if not capture.isOpened():
                    raise CameraNotFoundError(
                        f"Camera index {self._config.camera_index} could "
                        "not be opened (not connected, already in use by "
                        "another application, or invalid index). The "
                        "requested device is never silently replaced."
                    )
                self._apply_requested_settings(capture)
                self._verify_frames(capture)
            except BaseException:
                # Never leak a half-open handle on failure.
                capture.release()
                raise
            self._capture = capture
            self._info = self._read_info(capture, backend_name)
            logger.info(
                "Camera ready: index=%d %dx%d @ %.1ffps (%s)",
                self._info.index, self._info.width, self._info.height,
                self._info.fps, self._info.backend,
            )
            return self._info

    def close(self) -> None:
        """Release the camera handle.  Safe to call repeatedly."""
        with self._lock:
            capture, self._capture = self._capture, None
            self._info = None
        if capture is not None:
            capture.release()
            logger.info("Camera released")

    def __enter__(self) -> CameraManager:
        """Open the camera on context entry.

        Returns:
            CameraManager: The opened manager.
        """
        self.open()
        return self

    def __exit__(self, *exc: object) -> None:
        """Always release the camera on context exit."""
        self.close()

    # -- Frame acquisition -----------------------------------------------------

    def read_frame(self) -> object:
        """Read and validate one frame from the open camera.

        Returns:
            object: The frame (NumPy array from real OpenCV).

        Raises:
            CameraInUseError: If the camera is not open.
            FrameAcquisitionError: If the read fails or the frame is
                empty/invalid.
        """
        with self._lock:
            if self._capture is None:
                raise CameraInUseError(
                    "read_frame() called before open()"
                )
            ok, frame = self._capture.read()
        if not ok or frame is None or not _frame_is_valid(frame):
            raise FrameAcquisitionError(
                f"Failed to acquire a valid frame from camera "
                f"{self._config.camera_index}"
            )
        return frame

    def try_read_frame(self) -> object | None:
        """Read one frame, returning ``None`` instead of raising.

        Used by recorders that prefer to count dropped frames rather
        than abort on a transient read failure.

        Returns:
            object | None: Valid frame, or ``None``.
        """
        try:
            return self.read_frame()
        except FrameAcquisitionError:
            return None

    # -- Discovery ---------------------------------------------------------------

    @staticmethod
    def discover(
        indices: range = range(0, 4),
        capture_factory: CaptureFactory | None = None,
    ) -> list[CameraInfo]:
        """Probe device indices and report which ones yield frames.

        Each candidate is opened, verified with a single frame read,
        and released immediately.  Discovery is kept separate from
        recording so probing never starts a capture session.

        Args:
            indices: Device indices to probe.
            capture_factory: Injectable factory for tests.

        Returns:
            list[CameraInfo]: Info for every available camera found.
        """
        factory = capture_factory or _default_capture_factory
        found: list[CameraInfo] = []
        for index in indices:
            probe = CameraManager(
                CameraConfig(camera_index=index), capture_factory=factory
            )
            try:
                info = probe.open()
            except CameraError:
                continue
            finally:
                probe.close()
            found.append(info)
        return found

    # -- Internals -----------------------------------------------------------------

    def _backend(self) -> tuple[int, str]:
        """Return the ``(backend constant, display name)`` to open with.

        Returns:
            tuple[int, str]: OpenCV backend and its human name.
        """
        if platform.system() != "Windows" or not self._config.use_directshow:
            return 0, "default"
        try:
            import cv2

            return int(cv2.CAP_DSHOW), "DirectShow"
        except ImportError:
            return 0, "default"

    def _apply_requested_settings(self, capture: _CaptureLike) -> None:
        """Best-effort application of requested resolution/framerate.

        Unsupported values are ignored by the device; the *actual*
        values are read back afterwards and reported, never faked.

        Args:
            capture: Open capture handle.
        """
        try:
            import cv2

            width_prop = int(cv2.CAP_PROP_FRAME_WIDTH)
            height_prop = int(cv2.CAP_PROP_FRAME_HEIGHT)
            fps_prop = int(cv2.CAP_PROP_FPS)
        except ImportError:
            width_prop, height_prop, fps_prop = 3, 4, 5
        capture.set(width_prop, float(self._config.width))
        capture.set(height_prop, float(self._config.height))
        capture.set(fps_prop, float(self._config.fps))

    def _verify_frames(self, capture: _CaptureLike) -> None:
        """Read ``verify_frames`` frames to prove the device streams.

        Args:
            capture: Open capture handle.

        Raises:
            CameraNotFoundError: If no valid frame arrives.
        """
        for _ in range(max(1, self._config.verify_frames)):
            ok, frame = capture.read()
            if ok and frame is not None and _frame_is_valid(frame):
                return
        raise CameraNotFoundError(
            f"Camera index {self._config.camera_index} opened but "
            "produced no valid frames (invalid format, wrong index, "
            "or device busy). No substitute camera was tried."
        )

    def _read_info(self, capture: _CaptureLike, backend_name: str) -> CameraInfo:
        """Build :class:`CameraInfo` from the capture's actual values.

        Args:
            capture: Open capture handle.
            backend_name: Backend display name.

        Returns:
            CameraInfo: Negotiated capabilities.
        """
        try:
            import cv2

            width_prop = int(cv2.CAP_PROP_FRAME_WIDTH)
            height_prop = int(cv2.CAP_PROP_FRAME_HEIGHT)
            fps_prop = int(cv2.CAP_PROP_FPS)
        except ImportError:
            width_prop, height_prop, fps_prop = 3, 4, 5
        return CameraInfo(
            index=self._config.camera_index,
            width=int(capture.get(width_prop)),
            height=int(capture.get(height_prop)),
            fps=float(capture.get(fps_prop)),
            backend=backend_name,
            is_available=True,
        )


def _frame_is_valid(frame: object) -> bool:
    """Return True when ``frame`` looks like a usable image.

    Args:
        frame: Candidate frame payload.

    Returns:
        bool: Whether the frame has a non-empty 2D+ shape.
    """
    shape = getattr(frame, "shape", None)
    if shape is None:
        # Duck-typed frames without numpy shape (test fakes) are
        # accepted as long as they carry payload.
        return bool(frame)
    try:
        return len(shape) >= 2 and int(shape[0]) > 0 and int(shape[1]) > 0
    except (TypeError, ValueError, IndexError):
        return False
