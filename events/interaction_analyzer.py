"""Person-package interaction analysis for Layer 4.

Analyzes tracked people and packages over time: approaches, lingering
near a package, apparent pickups (package displacement while a person
is near), a package moving together with a person, disappearances
after interaction, and removal from the monitored area.  Observations
are recorded into the :class:`PackageMonitor` and converted into
candidate events by the theft detector / event engine.

This layer interprets behavior from tracked objects only — it never
touches video capture or detection models.
"""

from __future__ import annotations

from config.settings import (
    PEOPLE_CLASSES,
    EventSettings,
    RuntimeConfig,
)
from core.data_models import TrackedObject, VisualEvent
from events.package_monitor import Interaction, PackageMonitor, PackageRecord

__all__ = ["InteractionAnalyzer"]


class InteractionAnalyzer:
    """Detects and records person-package interactions.

    Args:
        config: Runtime configuration (thresholds + toggles).
        monitor: Package monitor that stores interaction history.
    """

    def __init__(self, config: RuntimeConfig, monitor: PackageMonitor) -> None:
        self._config = config
        self._monitor = monitor
        self._settings: EventSettings = config.events
        # Person track IDs seen near a package at least once.
        self._nearby_persons: dict[int, int] = {}

    def analyze(self, tracks: list[TrackedObject]) -> list[VisualEvent]:
        """Analyze one frame's tracks for interactions.

        Records interactions into the package monitor and returns
        candidate events (approach / pickup) for the engine to filter
        and de-duplicate.

        Args:
            tracks: Currently active tracked objects.

        Returns:
            list[VisualEvent]: Candidate interaction events.
        """
        events: list[VisualEvent] = []
        people = [
            t for t in tracks if t.class_name.lower() in PEOPLE_CLASSES
        ]
        packages = [
            r
            for r in self._monitor.all_records()
            if not r.is_missing
        ]
        proximity = self._settings.proximity_distance_px

        for record in packages:
            for person in people:
                distance = _center_distance(person.center, record.current_location)
                if distance <= proximity:
                    self._nearby_persons[person.track_id] = record.track_id
                    approach_event = self._record_near(
                        person, record, distance
                    )
                    if approach_event is not None:
                        events.append(approach_event)
                    pickup_event = self._check_pickup(
                        person, record, distance
                    )
                    if pickup_event is not None:
                        events.append(pickup_event)
                else:
                    self._nearby_persons.pop(person.track_id, None)

        events.extend(self._check_disappearances(tracks))
        return events

    def _record_near(
        self, person: TrackedObject, record: PackageRecord, distance: float
    ) -> VisualEvent | None:
        """Record an approach/near interaction.

        Args:
            person: The person track.
            record: Package record being approached.
            distance: Person-package center distance in pixels.

        Returns:
            VisualEvent | None: An ``approach`` candidate on first
                contact, otherwise ``None``.
        """
        kind = "approach"
        already = any(
            item.kind == kind and item.person_track_id == person.track_id
            for item in record.interactions
        )
        record.add_interaction(
            Interaction(
                person_track_id=person.track_id,
                package_track_id=record.track_id,
                kind=kind,
                timestamp=person.last_seen,
                distance_px=distance,
                package_moved_px=record.displacement_px,
            )
        )
        if already:
            return None
        return VisualEvent(
            event_type="person_approaching_package",
            confidence=0.6,
            description=(
                f"Person (track {person.track_id}) approaching package "
                f"(track {record.track_id})"
            ),
            involved_track_ids=(person.track_id, record.track_id),
            metadata={
                "distance_px": distance,
                "package_track_id": record.track_id,
            },
        )

    def _check_pickup(
        self, person: TrackedObject, record: PackageRecord, distance: float
    ) -> VisualEvent | None:
        """Detect apparent pickup: package moved while person nearby.

        Args:
            person: The person track.
            record: Package record.
            distance: Person-package center distance in pixels.

        Returns:
            VisualEvent | None: A pickup candidate, or ``None``.
        """
        moved = record.displacement_px
        if moved < self._settings.pickup_movement_px:
            return None
        already = any(
            item.kind == "pickup_move"
            and item.person_track_id == person.track_id
            for item in record.interactions
        )
        record.add_interaction(
            Interaction(
                person_track_id=person.track_id,
                package_track_id=record.track_id,
                kind="pickup_move",
                timestamp=person.last_seen,
                distance_px=distance,
                package_moved_px=moved,
            )
        )
        if already:
            return None
        return VisualEvent(
            event_type="package_pickup",
            confidence=0.62,
            description=(
                f"Package (track {record.track_id}) appears to be moving "
                f"with person (track {person.track_id}) nearby"
            ),
            involved_track_ids=(person.track_id, record.track_id),
            metadata={
                "distance_px": distance,
                "package_moved_px": moved,
                "package_track_id": record.track_id,
            },
        )

    def _check_disappearances(
        self, tracks: list[TrackedObject]
    ) -> list[VisualEvent]:
        """Emit events for packages that vanished after interaction.

        Args:
            tracks: Currently active tracked objects.

        Returns:
            list[VisualEvent]: Disappearance candidates.
        """
        events: list[VisualEvent] = []
        present_ids = {t.track_id for t in tracks}
        for record in self._monitor.missing_records():
            if record.track_id in present_ids:
                continue
            if record.disappeared_at is None:
                continue
            if record.has_interaction_kind("disappearance"):
                continue
            person_id = record.nearest_person_track()
            record.add_interaction(
                Interaction(
                    person_track_id=person_id if person_id is not None else -1,
                    package_track_id=record.track_id,
                    kind="disappearance",
                    timestamp=record.disappeared_at,
                    distance_px=0.0,
                    package_moved_px=record.displacement_px,
                )
            )
            involved = (
                (person_id, record.track_id)
                if person_id is not None
                else (record.track_id,)
            )
            events.append(
                VisualEvent(
                    event_type="package_disappearance",
                    confidence=0.5,
                    description=(
                        f"Package (track {record.track_id}) disappeared "
                        "after interaction; cause undetermined"
                    ),
                    involved_track_ids=involved,
                    metadata={
                        "package_track_id": record.track_id,
                        "had_person_interaction": person_id is not None,
                        "displacement_px": record.displacement_px,
                    },
                )
            )
        return events

    def recently_near_persons(self) -> dict[int, int]:
        """Return mapping of person track ID -> package track ID."""
        return dict(self._nearby_persons)


def _center_distance(
    a: tuple[float, float], b: tuple[float, float]
) -> float:
    """Return Euclidean distance between two center points.

    Args:
        a: First ``(x, y)`` point.
        b: Second ``(x, y)`` point.

    Returns:
        float: Distance in pixels.
    """
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
