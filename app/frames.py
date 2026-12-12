"""Frame representation and JPEG encoding for live preview.

Live preview uses MJPEG (``multipart/x-mixed-replace``) over the local
HTTP server: each camera frame is JPEG-encoded once in its capture
thread and the latest JPEG is fanned out to viewers. No browser
plugin, CDN script, or external service is involved.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

__all__ = ["LatestFrameBuffer", "encode_jpeg"]


def encode_jpeg(frame: object, quality: int = 80) -> bytes:
    """Encode one OpenCV BGR frame as JPEG bytes.

    Args:
        frame: NumPy BGR image array.
        quality: JPEG quality (1..100).

    Returns:
        bytes: JPEG payload.

    Raises:
        ValueError: If OpenCV cannot encode the frame.
    """
    import cv2

    ok, encoded = cv2.imencode(
        ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
    )
    if not ok or encoded is None:
        raise ValueError("Failed to JPEG-encode camera frame")
    return encoded.tobytes()


@dataclass(slots=True)
class _Slot:
    """One buffered latest frame."""

    jpeg: bytes
    sequence: int
    captured_at: float


class LatestFrameBuffer:
    """Thread-safe latest-JPEG slot per camera (bounded memory).

    Only the newest frame is retained: slow viewers skip frames
    instead of buffering unbounded video.
    """

    def __init__(self) -> None:
        self._lock = threading.Condition()
        self._slot: _Slot | None = None
        self._sequence = 0

    def put(self, jpeg: bytes) -> int:
        """Store the newest JPEG and wake viewers.

        Args:
            jpeg: Encoded frame.

        Returns:
            int: Monotonically increasing sequence number.
        """
        with self._lock:
            self._sequence += 1
            self._slot = _Slot(jpeg=jpeg, sequence=self._sequence, captured_at=time.time())
            self._lock.notify_all()
            return self._sequence

    def latest(self) -> tuple[bytes, int, float] | None:
        """Return ``(jpeg, sequence, captured_at)`` or None if empty."""
        with self._lock:
            if self._slot is None:
                return None
            return self._slot.jpeg, self._slot.sequence, self._slot.captured_at

    def wait_next(
        self, after_sequence: int, timeout: float = 5.0
    ) -> tuple[bytes, int, float] | None:
        """Wait for a frame newer than ``after_sequence``.

        Args:
            after_sequence: Last sequence already delivered.
            timeout: Seconds to wait before giving up.

        Returns:
            tuple[bytes, int, float] | None: Next frame, or None on timeout.
        """
        deadline = time.monotonic() + timeout
        with self._lock:
            while True:
                if self._slot is not None and self._slot.sequence > after_sequence:
                    return self._slot.jpeg, self._slot.sequence, self._slot.captured_at
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._lock.wait(timeout=remaining)
