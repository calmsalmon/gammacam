"""Live frame source for Layer 1 (Video Input).

Another application component submits frames through a thread-safe,
bounded queue via :meth:`LiveFrameSource.submit_frame`.  The queue
size and overflow behavior are configurable so a slow pipeline can
never grow memory without bound.  This source never accesses a
webcam; it only carries frames other components hand to it.

Typical integration::

    source = LiveFrameSource()
    source.start()
    source.submit_frame(numpy_image)      # from another thread/component
    frame = source.read()                  # VideoFrame or None
    source.stop()
"""

from __future__ import annotations

import queue
import threading
import time

from core.data_models import VideoFrame
from interfaces.video_source_interface import VideoSource

__all__ = ["LiveFrameSource"]


class LiveFrameSource(VideoSource):
    """Queue-backed video source for externally submitted frames.

    Args:
        max_queue_size: Maximum buffered frames.
        overflow: ``"drop_oldest"`` (default) discards the oldest
            queued frame when full; ``"drop_newest"`` discards the
            incoming frame.
        source_name: Name attached to produced frames.
    """

    def __init__(
        self,
        max_queue_size: int = 30,
        overflow: str = "drop_oldest",
        source_name: str = "live",
    ) -> None:
        if max_queue_size <= 0:
            raise ValueError("max_queue_size must be positive")
        if overflow not in {"drop_oldest", "drop_newest"}:
            raise ValueError(
                "overflow must be 'drop_oldest' or 'drop_newest', "
                f"got {overflow!r}"
            )
        self._queue: queue.Queue[VideoFrame] = queue.Queue(
            maxsize=max_queue_size
        )
        self._overflow = overflow
        self._source_name = source_name
        self._lock = threading.Lock()
        self._is_open = False
        self._next_frame_id = 0
        self._dropped_frames = 0

    def start(self) -> None:
        """Mark the source open and ready to accept frames."""
        with self._lock:
            self._is_open = True

    def submit_frame(
        self, image: object, timestamp: float | None = None
    ) -> bool:
        """Submit an externally produced frame (thread-safe).

        Args:
            image: Frame image as a NumPy array ``(H, W, C)``.
            timestamp: Capture time; defaults to ``time.time()``.

        Returns:
            bool: ``True`` when the frame was queued, ``False`` when
                it was dropped because the queue was full and the
                overflow policy is ``"drop_newest"``, or the source
                is closed.
        """
        if image is None:
            return False
        with self._lock:
            if not self._is_open:
                return False
            self._next_frame_id += 1
            frame_id = self._next_frame_id
        shape = getattr(image, "shape", None)
        width = int(shape[1]) if shape is not None and len(shape) >= 2 else 0
        height = int(shape[0]) if shape is not None and len(shape) >= 2 else 0
        frame = VideoFrame(
            frame_id=frame_id,
            image=image,
            timestamp=timestamp if timestamp is not None else time.time(),
            source_name=self._source_name,
            width=width,
            height=height,
        )
        if self._overflow == "drop_newest":
            try:
                self._queue.put_nowait(frame)
                return True
            except queue.Full:
                with self._lock:
                    self._dropped_frames += 1
                return False
        # drop_oldest: evict the oldest queued frame to make room.
        while True:
            try:
                self._queue.put_nowait(frame)
                return True
            except queue.Full:
                try:
                    self._queue.get_nowait()
                    with self._lock:
                        self._dropped_frames += 1
                except queue.Empty:
                    # Another consumer drained the queue meanwhile; retry.
                    continue

    def read(self) -> VideoFrame | None:
        """Return the oldest queued frame, or ``None`` if empty."""
        try:
            return self._queue.get_nowait()
        except queue.Empty:
            return None

    def stop(self) -> None:
        """Close the source and discard buffered frames."""
        with self._lock:
            self._is_open = False
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def is_open(self) -> bool:
        """Return whether the source has been started."""
        with self._lock:
            return self._is_open

    @property
    def queued_frames(self) -> int:
        """Return the number of frames currently buffered."""
        return self._queue.qsize()

    @property
    def dropped_frames(self) -> int:
        """Return how many frames were dropped due to a full queue."""
        with self._lock:
            return self._dropped_frames
