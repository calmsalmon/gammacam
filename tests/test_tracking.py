"""Tests for Layer 3 ByteTrack tracker.

Covers: stable ID assignment for a moving object, separate IDs for
separate objects, direction/velocity bookkeeping, occlusion tolerance,
track expiry, and bounded history.
"""

from __future__ import annotations

import unittest

from core.data_models import BoundingBox, Detection, DetectionResult
from tracking.bytetrack_tracker import ByteTrackTracker


def _det(
    class_name: str,
    x: float,
    y: float,
    frame_id: int,
    class_id: int = 0,
    confidence: float = 0.9,
) -> Detection:
    return Detection(
        class_id=class_id,
        class_name=class_name,
        confidence=confidence,
        bbox=BoundingBox(x, y, x + 40.0, y + 80.0),
        frame_id=frame_id,
    )


def _result(dets: list[Detection], frame_id: int, ts: float) -> DetectionResult:
    return DetectionResult(
        frame_id=frame_id, detections=tuple(dets), timestamp=ts
    )


class TestTracking(unittest.TestCase):
    """Tracker association and lifecycle behavior."""

    def test_stable_id_for_moving_object(self) -> None:
        tracker = ByteTrackTracker(min_hits=1)
        ids: list[int] = []
        for step in range(5):
            result = _result(
                [_det("person", 100.0 + step * 5, 100.0, step)], step, float(step)
            )
            tracks = tracker.update(result, float(step))
            self.assertEqual(len(tracks), 1)
            ids.append(tracks[0].track_id)
        self.assertEqual(len(set(ids)), 1)

    def test_separate_ids_for_separate_objects(self) -> None:
        tracker = ByteTrackTracker(min_hits=1)
        result = _result(
            [_det("person", 10.0, 10.0, 0), _det("car", 400.0, 300.0, 0, 2)],
            0,
            0.0,
        )
        tracks = tracker.update(result, 0.0)
        self.assertEqual(len(tracks), 2)
        self.assertEqual({t.class_name for t in tracks}, {"person", "car"})

    def test_direction_and_center_update(self) -> None:
        tracker = ByteTrackTracker(min_hits=1)
        tracker.update(_result([_det("person", 100.0, 100.0, 0)], 0, 0.0), 0.0)
        tracks = tracker.update(
            _result([_det("person", 120.0, 100.0, 1)], 1, 1.0), 1.0
        )
        self.assertEqual(len(tracks), 1)
        track = tracks[0]
        self.assertEqual(track.frame_count, 2)
        self.assertEqual(track.direction, (20.0, 0.0))
        self.assertEqual(track.center, (140.0, 140.0))

    def test_position_history_recorded(self) -> None:
        tracker = ByteTrackTracker(min_hits=1)
        for step in range(3):
            tracker.update(
                _result([_det("person", 100.0 + step * 10, 100.0, step)], step, float(step)),
                float(step),
            )
        track = tracker.get_track(1)
        self.assertIsNotNone(track)
        assert track is not None
        self.assertEqual(len(track.position_history), 3)
        self.assertEqual(track.position_history[0][1], (120.0, 140.0))

    def test_occlusion_tolerance(self) -> None:
        tracker = ByteTrackTracker(min_hits=1, max_age_seconds=5.0)
        tracker.update(_result([_det("person", 100.0, 100.0, 0)], 0, 0.0), 0.0)
        # Object occluded for two frames.
        empty = _result([], 1, 1.0)
        self.assertEqual(tracker.update(empty, 1.0), [])
        self.assertIsNotNone(tracker.get_track(1))
        # Reappears near the same spot: same track ID resumes.
        tracks = tracker.update(
            _result([_det("person", 105.0, 100.0, 3)], 3, 3.0), 3.0
        )
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0].track_id, 1)
        self.assertTrue(tracks[0].is_active)

    def test_track_expiry(self) -> None:
        tracker = ByteTrackTracker(min_hits=1, max_age_seconds=2.0)
        tracker.update(_result([_det("person", 100.0, 100.0, 0)], 0, 0.0), 0.0)
        removed = tracker.expire_old_tracks(10.0)
        self.assertEqual(removed, 1)
        self.assertIsNone(tracker.get_track(1))

    def test_min_hits_suppresses_new_tracks(self) -> None:
        tracker = ByteTrackTracker(min_hits=2)
        first = tracker.update(
            _result([_det("person", 100.0, 100.0, 0)], 0, 0.0), 0.0
        )
        self.assertEqual(first, [])
        second = tracker.update(
            _result([_det("person", 102.0, 100.0, 1)], 1, 1.0), 1.0
        )
        self.assertEqual(len(second), 1)

    def test_history_trimmed_to_bound(self) -> None:
        tracker = ByteTrackTracker(min_hits=1, max_history=3)
        for step in range(6):
            tracker.update(
                _result([_det("person", 100.0 + step * 2, 100.0, step)], step, float(step)),
                float(step),
            )
            tracker.trim_history()
        track = tracker.get_track(1)
        self.assertIsNotNone(track)
        assert track is not None
        self.assertLessEqual(len(track.position_history), 3 + 1)  # +1 pre-trim


if __name__ == "__main__":
    unittest.main()
