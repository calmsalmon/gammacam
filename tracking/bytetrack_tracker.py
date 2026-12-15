"""ByteTrack-style object tracker for Layer 3 (Object Tracking).

Associates detections with existing tracks across frames using IoU
matching (with a center-distance fallback for slow/occluded movement),
assigns stable tracking IDs, records position history, tracks motion
direction and visibility duration, tolerates temporary occlusion, and
expires stale tracks so history retention is bounded.

The tracker is fully independent of event detection: it only reports
``TrackedObject`` structures.
"""

from __future__ import annotations

from core.data_models import Detection, DetectionResult, TrackedObject
from interfaces.tracker_interface import ObjectTracker

__all__ = ["ByteTrackTracker"]


class ByteTrackTracker(ObjectTracker):
    """IoU-based multi-object tracker with ByteTrack-style matching.

    Args:
        iou_threshold: Minimum IoU for primary association.
        second_chance_iou: Lower IoU accepted in the second matching
            pass (ByteTrack's low-score association step).
        max_age_seconds: Seconds before an unseen track expires.
        min_hits: Minimum observations before a track is reported.
        max_history: Maximum position samples kept per track.
        center_distance_fallback_px: If set, an unmatched detection may
            still join a track when their centers are within this many
            pixels (helps with fast motion / partial occlusion).
    """

    def __init__(
        self,
        iou_threshold: float = 0.3,
        second_chance_iou: float = 0.1,
        max_age_seconds: float = 5.0,
        min_hits: int = 2,
        max_history: int = 300,
        center_distance_fallback_px: float | None = 80.0,
    ) -> None:
        self._iou_threshold = float(iou_threshold)
        self._second_chance_iou = float(second_chance_iou)
        self._max_age_seconds = float(max_age_seconds)
        self._min_hits = int(min_hits)
        self._max_history = int(max_history)
        self._center_fallback = center_distance_fallback_px
        self._tracks: dict[int, TrackedObject] = {}
        self._next_id = 1

    # -- Core update ---------------------------------------------------------

    def update(
        self, detections: DetectionResult, timestamp: float | None = None
    ) -> list[TrackedObject]:
        """Associate this frame's detections with existing tracks.

        Args:
            detections: Detections for the current frame.
            timestamp: Observation time; defaults to the result time.

        Returns:
            list[TrackedObject]: Tracks considered visible/confirmed
                in this frame.
        """
        now = timestamp if timestamp is not None else detections.timestamp
        current = list(detections.detections)
        matched_tracks: set[int] = set()
        matched_detections: set[int] = set()

        # Pass 1: strict IoU matching (greedy by best IoU).
        self._match_by_iou(
            current, matched_tracks, matched_detections,
            self._iou_threshold, now,
        )
        # Pass 2: relaxed IoU matching for remaining items.
        self._match_by_iou(
            current, matched_tracks, matched_detections,
            self._second_chance_iou, now,
        )
        # Pass 3: center-distance fallback (fast motion / occlusion).
        if self._center_fallback is not None:
            self._match_by_center_distance(
                current, matched_tracks, matched_detections, now
            )

        # Unmatched tracks become invisible (potentially occluded).
        for track in self._tracks.values():
            if track.track_id not in matched_tracks:
                track.mark_invisible()

        # Unmatched detections start new tracks.
        for index, detection in enumerate(current):
            if index in matched_detections:
                continue
            self._start_track(detection, now)
            matched_detections.add(index)

        self.expire_old_tracks(now)
        return [
            track
            for track in self._tracks.values()
            if track.is_active and track.frame_count >= self._min_hits
        ]

    def _match_by_iou(
        self,
        detections: list[Detection],
        matched_tracks: set[int],
        matched_detections: set[int],
        threshold: float,
        now: float,
    ) -> None:
        """Greedily match detections to tracks by IoU.

        Args:
            detections: Current frame detections.
            matched_tracks: Track IDs already matched this frame.
            matched_detections: Detection indices already matched.
            threshold: Minimum IoU required.
            now: Current timestamp.
        """
        candidates: list[tuple[float, int, int]] = []
        for det_index, detection in enumerate(detections):
            if det_index in matched_detections:
                continue
            for track in self._tracks.values():
                if track.track_id in matched_tracks:
                    continue
                if track.class_name != detection.class_name:
                    continue
                score = track.bbox.iou(detection.bbox)
                if score >= threshold:
                    candidates.append((score, det_index, track.track_id))
        candidates.sort(reverse=True)
        used_tracks: set[int] = set()
        used_dets: set[int] = set()
        for _score, det_index, track_id in candidates:
            if det_index in used_dets or track_id in used_tracks:
                continue
            used_dets.add(det_index)
            used_tracks.add(track_id)
            matched_tracks.add(track_id)
            matched_detections.add(det_index)
            detection = detections[det_index]
            self._tracks[track_id].update(
                detection.bbox, detection.confidence, now
            )

    def _match_by_center_distance(
        self,
        detections: list[Detection],
        matched_tracks: set[int],
        matched_detections: set[int],
        now: float,
    ) -> None:
        """Match remaining items by nearest box center.

        Args:
            detections: Current frame detections.
            matched_tracks: Track IDs already matched this frame.
            matched_detections: Detection indices already matched.
            now: Current timestamp.
        """
        assert self._center_fallback is not None
        candidates: list[tuple[float, int, int]] = []
        for det_index, detection in enumerate(detections):
            if det_index in matched_detections:
                continue
            for track in self._tracks.values():
                if track.track_id in matched_tracks:
                    continue
                if track.class_name != detection.class_name:
                    continue
                distance = track.bbox.center_distance(detection.bbox)
                if distance <= self._center_fallback:
                    candidates.append((distance, det_index, track.track_id))
        candidates.sort()  # nearest first
        used_tracks: set[int] = set()
        used_dets: set[int] = set()
        for _distance, det_index, track_id in candidates:
            if det_index in used_dets or track_id in used_tracks:
                continue
            used_dets.add(det_index)
            used_tracks.add(track_id)
            matched_tracks.add(track_id)
            matched_detections.add(det_index)
            detection = detections[det_index]
            self._tracks[track_id].update(
                detection.bbox, detection.confidence, now
            )

    def _start_track(self, detection: Detection, now: float) -> TrackedObject:
        """Create a new track for an unmatched detection.

        Args:
            detection: The detection that starts the track.
            now: Current timestamp.

        Returns:
            TrackedObject: The newly created track.
        """
        track = TrackedObject(
            track_id=self._next_id,
            class_name=detection.class_name,
            confidence=detection.confidence,
            bbox=detection.bbox,
            center=detection.bbox.center,
            first_seen=now,
            last_seen=now,
            position_history=[(now, detection.bbox.center)],
            is_active=True,
            frame_count=1,
        )
        self._next_id += 1
        self._tracks[track.track_id] = track
        return track

    # -- Queries / lifecycle -------------------------------------------------

    def get_active_tracks(self) -> list[TrackedObject]:
        """Return tracks matched recently (still considered alive)."""
        return [
            track
            for track in self._tracks.values()
            if track.is_active and track.frame_count >= self._min_hits
        ]

    def get_track(self, track_id: int) -> TrackedObject | None:
        """Return a track by ID, or ``None`` if unknown/expired."""
        return self._tracks.get(track_id)

    def expire_old_tracks(self, now: float | None = None) -> int:
        """Remove tracks unseen for longer than ``max_age_seconds``.

        Args:
            now: Current time.  Defaults to the latest track's
                ``last_seen`` (or wall clock when empty) so tests with
                synthetic timestamps stay deterministic.

        Returns:
            int: Number of tracks removed.
        """
        if not self._tracks:
            return 0
        if now is None:
            now = max(track.last_seen for track in self._tracks.values())
        expired = [
            track_id
            for track_id, track in self._tracks.items()
            if now - track.last_seen > self._max_age_seconds
        ]
        for track_id in expired:
            del self._tracks[track_id]
        return len(expired)

    def trim_history(self) -> None:
        """Bound per-track position history to ``max_history`` samples."""
        for track in self._tracks.values():
            excess = len(track.position_history) - self._max_history
            if excess > 0:
                del track.position_history[:excess]

    @property
    def track_count(self) -> int:
        """Return the number of live tracks."""
        return len(self._tracks)
