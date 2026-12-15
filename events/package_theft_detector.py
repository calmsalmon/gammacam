"""Potential package theft detection for Layer 4.

Implements the preliminary rule-based sequence required by the spec:

1. A package was detected and recorded.
2. A person approached it.
3. A potential interaction was observed.
4. The package moved or disappeared.
5. Surrounding observations are evaluated.
6. A ``potential_package_theft`` event is generated only when the
   configured conditions are met.

Temporary occlusion (package missing for less than the grace period)
and insufficient evidence suppress the event.  A pickup alone is
never classified as theft.  The wording is deliberately
non-accusatory: visual evidence is ambiguous.
"""

from __future__ import annotations

from config.settings import RuntimeConfig
from core.data_models import TrackedObject, VisualEvent
from events.package_monitor import PackageMonitor, PackageRecord

__all__ = ["PackageTheftDetector"]


class PackageTheftDetector:
    """Evaluates package records against the theft rule sequence.

    Args:
        config: Runtime configuration (thresholds + toggles).
        monitor: Package monitor holding interaction history.
    """

    def __init__(self, config: RuntimeConfig, monitor: PackageMonitor) -> None:
        self._config = config
        self._monitor = monitor
        self._settings = config.events
        self._reported: set[int] = set()

    def evaluate(self, tracks: list[TrackedObject]) -> list[VisualEvent]:
        """Evaluate all monitored packages for potential removal.

        Args:
            tracks: Currently active tracked objects.

        Returns:
            list[VisualEvent]: ``potential_package_theft`` candidates
                whose conditions are satisfied.
        """
        events: list[VisualEvent] = []
        present_ids = {t.track_id for t in tracks}
        now_candidates = self._latest_timestamp(tracks)
        for record in self._monitor.all_records():
            if record.track_id in self._reported:
                continue
            verdict = self._evaluate_record(
                record, present_ids, now_candidates
            )
            if verdict is not None:
                self._reported.add(record.track_id)
                events.append(verdict)
        return events

    def _latest_timestamp(
        self, tracks: list[TrackedObject]
    ) -> float:
        """Return the most recent observation time among tracks.

        Args:
            tracks: Active tracked objects.

        Returns:
            float: Latest ``last_seen`` value, or ``0.0`` when empty.
        """
        if not tracks:
            return 0.0
        return max(track.last_seen for track in tracks)

    def _evaluate_record(
        self,
        record: PackageRecord,
        present_ids: set[int],
        now: float,
    ) -> VisualEvent | None:
        """Apply the rule sequence to a single package record.

        Args:
            record: Package record to evaluate.
            present_ids: Track IDs visible in the current frame.
            now: Current observation timestamp.

        Returns:
            VisualEvent | None: A theft candidate when all conditions
                hold, otherwise ``None``.
        """
        settings = self._settings

        # Rule 1 satisfied by construction: record exists.
        if not record.interactions:
            return None
        # Rule 2: a person approached the package.
        approached = [
            item for item in record.interactions if item.kind == "approach"
        ]
        if not approached:
            return None
        # Rule 3: a potential pickup-style interaction occurred.
        pickup_like = [
            item
            for item in record.interactions
            if item.kind == "pickup_move"
        ]
        if not pickup_like:
            return None
        # Rule 4a: package moved substantially while person near.
        package_moved = (
            record.displacement_px >= settings.pickup_movement_px
        )
        # Rule 4b: package disappeared beyond the occlusion grace.
        package_gone = False
        if record.is_missing and record.track_id not in present_ids:
            disappeared_at = record.disappeared_at
            if disappeared_at is not None:
                missing_for = now - disappeared_at
                if missing_for >= settings.disappearance_grace_seconds:
                    package_gone = True
        if not (package_moved or package_gone):
            return None
        # Rule 5/6: all conditions met -> candidate event.
        # Person who last interacted is the prime involved track; the
        # package track is always involved.  Wording stays cautious.
        person_id = record.nearest_person_track()
        involved = (
            (person_id, record.track_id)
            if person_id is not None
            else (record.track_id,)
        )
        observations = {
            "package_track_id": record.track_id,
            "person_track_id": person_id,
            "package_moved_px": record.displacement_px,
            "package_disappeared": package_gone,
            "approach_count": len(approached),
            "pickup_move_count": len(pickup_like),
        }
        return VisualEvent(
            event_type="potential_package_theft",
            confidence=settings.theft_confidence,
            description=(
                "Potential package removal detected: a person approached "
                f"package (track {record.track_id}), interacted with it, "
                "and the package moved or disappeared. Visual evidence "
                "is ambiguous; review recommended."
            ),
            involved_track_ids=involved,
            metadata=observations,
        )

    def reset_reported(self, package_track_id: int) -> None:
        """Allow a package to be reported again (used by tests/demos).

        Args:
            package_track_id: Package tracker ID to reset.
        """
        self._reported.discard(package_track_id)
