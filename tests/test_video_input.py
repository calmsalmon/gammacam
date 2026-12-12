"""Tests for Layer 1 video input sources.

Covers: live queue submission/retrieval order, thread-safe producer
threads, bounded queue overflow policies, closed-source behavior,
invalid (None) frames, and file-source missing-file errors.  The
webcam is never touched.
"""

from __future__ import annotations

import threading
import unittest
from pathlib import Path

import numpy as np

from video.file_source import FileVideoSource, VideoSourceError
from video.live_frame_source import LiveFrameSource


def _image(value: int = 0) -> np.ndarray:
    return np.full((10, 20, 3), value, dtype=np.uint8)


class TestLiveFrameSource(unittest.TestCase):
    """LiveFrameSource queue behavior."""

    def test_submit_and_read_round_trip(self) -> None:
        source = LiveFrameSource()
        source.start()
        self.assertTrue(source.is_open())
        self.assertTrue(source.submit_frame(_image(7)))
        frame = source.read()
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertEqual(frame.frame_id, 1)
        self.assertEqual(frame.width, 20)
        self.assertEqual(frame.height, 10)
        self.assertIsNone(source.read())
        source.stop()
        self.assertFalse(source.is_open())

    def test_submit_before_start_rejected(self) -> None:
        source = LiveFrameSource()
        self.assertFalse(source.submit_frame(_image()))

    def test_none_frame_rejected(self) -> None:
        source = LiveFrameSource()
        source.start()
        self.assertFalse(source.submit_frame(None))
        self.assertIsNone(source.read())

    def test_fifo_order_preserved(self) -> None:
        source = LiveFrameSource(max_queue_size=10)
        source.start()
        for value in (1, 2, 3):
            source.submit_frame(_image(value))
        frames = [source.read(), source.read(), source.read()]
        self.assertEqual([f.frame_id for f in frames if f is not None], [1, 2, 3])

    def test_drop_oldest_overflow(self) -> None:
        source = LiveFrameSource(max_queue_size=2, overflow="drop_oldest")
        source.start()
        for _ in range(5):
            self.assertTrue(source.submit_frame(_image()))
        self.assertEqual(source.queued_frames, 2)
        self.assertEqual(source.dropped_frames, 3)
        first = source.read()
        self.assertIsNotNone(first)
        assert first is not None
        self.assertEqual(first.frame_id, 4)
        source.stop()

    def test_drop_newest_overflow(self) -> None:
        source = LiveFrameSource(max_queue_size=2, overflow="drop_newest")
        source.start()
        results = [source.submit_frame(_image()) for _ in range(4)]
        self.assertEqual(results, [True, True, False, False])
        self.assertEqual(source.dropped_frames, 2)
        source.stop()

    def test_thread_safe_producers(self) -> None:
        source = LiveFrameSource(max_queue_size=1000)
        source.start()

        def produce(count: int) -> None:
            for _ in range(count):
                source.submit_frame(_image())

        threads = [
            threading.Thread(target=produce, args=(25,)) for _ in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(source.queued_frames, 100)
        source.stop()

    def test_invalid_overflow_rejected(self) -> None:
        with self.assertRaises(ValueError):
            LiveFrameSource(overflow="explode")


class TestFileVideoSource(unittest.TestCase):
    """FileVideoSource error handling (no webcam fallback)."""

    def test_missing_file_raises_quickly(self) -> None:
        source = FileVideoSource(Path("missing/video.mp4"))
        with self.assertRaises(VideoSourceError):
            source.start()

    def test_read_before_start_returns_none(self) -> None:
        source = FileVideoSource(Path("anything.mp4"))
        self.assertIsNone(source.read())
        self.assertFalse(source.is_open())


if __name__ == "__main__":
    unittest.main()
