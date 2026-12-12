"""Package monitoring for Layer 4 (Event Intelligence).

Maintains a record for every package-class object the tracker has
seen: initial and current location, first/last detection times,
visibility state, and associated human interactions.  The monitor is
pure bookkeeping — it makes no theft judgments; the
:class:`~events.package_theft_detector.PackageTheftDetector` reads
these records and applies the rule sequence.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from config.settings import PACKAGE_CLASSES
from core.data_models import TrackedObject

__all__ = ["Interaction", "PackageMonitor", "PackageRecord"]


@dataclass(slots=True)
class Interaction:
    """A recorded person-package interaction observation.

    Attributes:
        person_track_id: Track ID of the interacting person.
        package_track_id: Track ID of the package.
        kind: ``"approach"``, ``"near"``, ``"pickup_move"``, or
            ``"disappearance"``.
        timestamp: When the interaction was observed.
        distance_px: Center distance between person and package.
        package_moved_px: Package displacement from its initial spot.
    """

    person_track_id: int
    package_track_id: int
    kind: str
    timestamp: float
    distance_px: float = 0.0
    package_moved_px: float = 0.0


@dataclass(slots=True)
class PackageRecord:
    """Monitored state for a single package track.

    Attributes:
        package_id: Package identifier (the tracker track ID).
        track_id: Tracker track ID for this package.
        initial_location: Center where the package was first seen.
        current_location: Most recent package center.
        first_detected_at: Timestamp of first detection.
        last_detected_at: Timestamp of most recent detection.
        is_visible: Whether the package was matched this frame.
        is_missing: Whether the package is currently gone (track no
            longer reported / expired).
        disappeared_at: When the package was last seen before going
            missing, if applicable.
        interactions: Recorded person interactions.
        initial_bbox_str: Debug-friendly initial bounding box.
    """

    package_id: int
    track_id: int
    initial_location: tuple[float, float]
    current_location: tuple[float, float]
    first_detected_at: float
    last_detected_at: float
    is_visible: bool = True
    is_missing: bool = False
    disappeared_at: float | None = None
    interactions: list[Interaction] = field(default_factory=list)
    initial_bbox_str: str = ""

    @property
    def displacement_px(self) -> float:
        """Return distance the package has moved from its first spot."""
        dx = self.current_location[0] - self.initial_location[0]
        dy = self.current_location[1] - self.initial_location[1]
        return (dx * dx + dy * dy) ** 0.5

    @property
    def age_seconds(self) -> float:
        """Return seconds since the package was first detected."""
        return self.last_detected_at - self.first_detected_at

    def add_interaction(self, interaction: Interaction) -> None:
        """Record an interaction.

        Args:
            interaction: The interaction to record.
        """
        self.interactions.append(interaction)

    def has_interaction_kind(self, kind: str) -> bool:
        """Return True when an interaction of ``kind`` was recorded.

        Args:
            kind: Interaction kind to look for.

        Returns:
            bool: Whether such an interaction exists.
        """
        return any(item.kind == kind for item in self.interactions)

    def nearest_person_track(self) -> int | None:
        """Return the most recently interacting person track ID."""
        for item in reversed(self.interactions):
            return item.person_track_id
        return None


class PackageMonitor:
    """Tracks package-class objects and their interaction history."""

    def __init__(self) -> None:
        self._records: dict[int, PackageRecord] = {}

    def update(self, tracks: list[TrackedObject]) -> None:
        """Refresh package records from the current tracked objects.

        New package-class tracks create records.  Package tracks absent
        from ``tracks`` are flagged missing (their disappearance time
        is the last time they were seen) so downstream rules can apply
        an occlusion grace period before concluding removal.

        Args:
            tracks: Currently active (confirmed) tracked objects.
        """
        present_ids: set[int] = set()
        for track in tracks:
            if track.class_name.lower() not in PACKAGE_CLASSES:
                continue
            present_ids.add(track.track_id)
            record = self._records.get(track.track_id)
            if record is None:
                bbox = track.bbox
                record = PackageRecord(
                    package_id=track.track_id,
                    track_id=track.track_id,
                    initial_location=track.center,
                    current_location=track.center,
                    first_detected_at=track.first_seen,
                    last_detected_at=track.last_seen,
                    is_visible=True,
                    initial_bbox_str=(
                        f"({bbox.x_min:.0f},{bbox.y_min:.0f})-"
                        f"({bbox.x_max:.0f},{bbox.y_max:.0f})"
                    ),
                )
                self._records[track.track_id] = record
            else:
                record.current_location = track.center
                record.last_detected_at = track.last_seen
                record.is_visible = True
                record.is_missing = False
                record.disappeared_at = None
        for track_id, record in self._records.items():
            if track_id not in present_ids and not record.is_missing:
                record.is_visible = False
                record.is_missing = True
                record.disappeared_at = record.last_detected_at

    def get_record(self, package_track_id: int) -> PackageRecord | None:
        """Return the record for a package track, if monitored.

        Args:
            package_track_id: Tracker track ID of the package.

        Returns:
            PackageRecord | None: The record, or ``None``.
        """
        return self._records.get(package_track_id)

    def all_records(self) -> list[PackageRecord]:
        """Return all monitored package records."""
        return list(self._records.values())

    def missing_records(self) -> list[PackageRecord]:
        """Return records for packages currently gone."""
        return [r for r in self._records.values() if r.is_missing]

    def forget(self, package_track_id: int) -> None:
        """Drop a package record (used after cleanup).

        Args:
            package_track_id: Tracker track ID to remove.
        """
        self._records.pop(package_track_id, None)

    @property
    def package_count(self) -> int:
        """Return how many packages are being monitored."""
        return len(self._records)
