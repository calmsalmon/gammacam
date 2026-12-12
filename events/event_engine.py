"""Event engine for Layer 4 (Event Intelligence).

Coordinates the package monitor, interaction analyzer, and theft
detector; generates delivery, unattended-package, and person/vehicle
entry-exit events; applies the independent event toggles; and
suppresses duplicates.  The engine only consumes ``TrackedObject``
lists — it never touches video capture or detector models.
"""

from __future__ import annotations

import threading

from config.settings import (
    PEOPLE_CLASSES,
    VEHICLE_CLASSES,
    RuntimeConfig,
)
from core.data_models import TrackedObject, VisualEvent
from events.interaction_analyzer import InteractionAnalyzer
from events.package_monitor import PackageMonitor
from events.package_theft_detector import PackageTheftDetector

__all__ = ["EventEngine"]

# Event types the engine can emit, mapped to their toggle keys.
EVENT_TOGGLE_MAP: dict[str, str] = {
    "package_delivery": "package_delivery",
    "package_pickup": "package_pickup",
    "potential_package_theft": "potential_package_theft",
    "unattended_package": "unattended_package",
    "person_entry": "person_entry_exit",
    "person_exit": "person_entry_exit",
    "vehicle_entry": "vehicle_entry_exit",
    "vehicle_exit": "vehicle_entry_exit",
    "suspicious_interaction": "suspicious_interaction",
    "person_approaching_package": "suspicious_interaction",
    "package_disappearance": "suspicious_interaction",
}


class EventEngine:
    """Behavioral analysis over tracked objects.

    Args:
        config: Runtime configuration (toggles + thresholds).
    """

    def __init__(self, config: RuntimeConfig) -> None:
        self._config = config
        self._monitor = PackageMonitor()
        self._analyzer = InteractionAnalyzer(config, self._monitor)
        self._theft = PackageTheftDetector(config, self._monitor)
        self._lock = threading.RLock()
        self._seen_track_ids: set[int] = set()
        self._last_event_at: dict[tuple[str, tuple[int, ...]], float] = {}
        self._delivered_packages: set[int] = set()
        self._flagged_unattended: set[int] = set()

    @property
    def monitor(self) -> PackageMonitor:
        """Return the underlying package monitor."""
        return self._monitor

    def process(self, tracks: list[TrackedObject]) -> list[VisualEvent]:
        """Analyze one frame's tracks and return enabled events.

        Args:
            tracks: Currently active tracked objects.

        Returns:
            list[VisualEvent]: Events that passed their toggles and
                duplicate suppression.
        """
        with self._lock:
            self._monitor.update(tracks)
            candidates: list[VisualEvent] = []
            candidates.extend(self._analyzer.analyze(tracks))
            candidates.extend(self._theft.evaluate(tracks))
            candidates.extend(self._delivery_events(tracks))
            candidates.extend(self._unattended_events(tracks))
            candidates.extend(self._entry_exit_events(tracks))
            return self._filter(candidates, tracks)

    # -- Candidate generators ------------------------------------------------

    def _delivery_events(
        self, tracks: list[TrackedObject]
    ) -> list[VisualEvent]:
        """Emit a delivery event the first time a package appears.

        A package appearing in the monitored area is treated as a
        delivery observation (the mechanism of placement is unknown).

        Args:
            tracks: Active tracked objects.

        Returns:
            list[VisualEvent]: Delivery candidates.
        """
        events: list[VisualEvent] = []
        for record in self._monitor.all_records():
            if record.track_id in self._delivered_packages:
                continue
            self._delivered_packages.add(record.track_id)
            events.append(
                VisualEvent(
                    event_type="package_delivery",
                    confidence=0.7,
                    description=(
                        f"Package detected in monitored area "
                        f"(track {record.track_id})"
                    ),
                    involved_track_ids=(record.track_id,),
                    metadata={
                        "package_track_id": record.track_id,
                        "initial_location": record.initial_location,
                    },
                )
            )
        return events

    def _unattended_events(
        self, tracks: list[TrackedObject]
    ) -> list[VisualEvent]:
        """Emit an event when a package sits unattended too long.

        "Unattended" means no person has been near the package for at
        least ``unattended_seconds`` after it was first detected.

        Args:
            tracks: Active tracked objects.

        Returns:
            list[VisualEvent]: Unattended-package candidates.
        """
        events: list[VisualEvent] = []
        now = self._latest_timestamp(tracks)
        if now <= 0.0:
            return events
        threshold = self._config.events.unattended_seconds
        recently_near = self._analyzer.recently_near_persons()
        for record in self._monitor.all_records():
            if record.is_missing:
                continue
            if record.track_id in self._flagged_unattended:
                continue
            if now - record.first_detected_at < threshold:
                continue
            if record.track_id in recently_near.values():
                continue
            self._flagged_unattended.add(record.track_id)
            events.append(
                VisualEvent(
                    event_type="unattended_package",
                    confidence=0.65,
                    description=(
                        f"Package (track {record.track_id}) has been "
                        f"unattended for over {threshold:.0f}s"
                    ),
                    involved_track_ids=(record.track_id,),
                    metadata={
                        "package_track_id": record.track_id,
                        "unattended_seconds": now - record.first_detected_at,
                        "location": record.current_location,
                    },
                )
            )
        return events

    def _entry_exit_events(
        self, tracks: list[TrackedObject]
    ) -> list[VisualEvent]:
        """Emit entry/exit events for people and vehicles.

        A track seen for the first time is an "entry"; a previously
        seen track that is now absent is an "exit".  Exit detection
        uses the engine's own memory because the tracker may expire
        tracks.

        Args:
            tracks: Active tracked objects.

        Returns:
            list[VisualEvent]: Entry/exit candidates.
        """
        events: list[VisualEvent] = []
        current_ids = {t.track_id for t in tracks}
        by_id = {t.track_id: t for t in tracks}
        for track in tracks:
            if track.track_id in self._seen_track_ids:
                continue
            self._seen_track_ids.add(track.track_id)
            events.append(self._entry_event(track))
        exited = self._seen_track_ids - current_ids
        for track_id in sorted(exited):
            track = by_id.get(track_id)
            # We no longer have the track object; synthesize minimal
            # info from the class implied by earlier events is not
            # possible, so use the monitor-independent record below.
            events.append(self._exit_event(track_id, track))
            self._seen_track_ids.discard(track_id)
        return events

    def _entry_event(self, track: TrackedObject) -> VisualEvent:
        """Build an entry event for a newly seen track.

        Args:
            track: The newly seen tracked object.

        Returns:
            VisualEvent: Entry event.
        """
        class_name = track.class_name.lower()
        if class_name in PEOPLE_CLASSES:
            event_type = "person_entry"
            description = f"Person entered monitored area (track {track.track_id})"
        elif class_name in VEHICLE_CLASSES:
            event_type = "vehicle_entry"
            description = (
                f"Vehicle entered monitored area (track {track.track_id})"
            )
        else:
            event_type = "object_entry"
            description = (
                f"Object entered monitored area (track {track.track_id})"
            )
        return VisualEvent(
            event_type=event_type,
            confidence=0.8,
            description=description,
            involved_track_ids=(track.track_id,),
            metadata={
                "class_name": track.class_name,
                "location": track.center,
            },
        )

    def _exit_event(
        self, track_id: int, track: TrackedObject | None
    ) -> VisualEvent:
        """Build an exit event for a track that disappeared.

        Args:
            track_id: The departed track ID.
            track: Track object if still available, else ``None``.

        Returns:
            VisualEvent: Exit event.
        """
        if track is not None:
            class_name = track.class_name.lower()
            if class_name in PEOPLE_CLASSES:
                event_type = "person_exit"
            elif class_name in VEHICLE_CLASSES:
                event_type = "vehicle_exit"
            else:
                event_type = "object_exit"
        else:
            # Track object unavailable (expired by tracker); classify
            # conservatively from the package monitor when relevant.
            record = self._monitor.get_record(track_id)
            if record is not None:
                event_type = "object_exit"
            else:
                event_type = "object_exit"
        kind = "person" if event_type.startswith("person") else (
            "vehicle" if event_type.startswith("vehicle") else "object"
        )
        return VisualEvent(
            event_type=event_type,
            confidence=0.7,
            description=f"{kind.capitalize()} left monitored area (track {track_id})",
            involved_track_ids=(track_id,),
            metadata={"class_name": getattr(track, "class_name", "unknown")},
        )

    # -- Filtering -----------------------------------------------------------

    def _filter(
        self, candidates: list[VisualEvent], tracks: list[TrackedObject]
    ) -> list[VisualEvent]:
        """Apply event toggles and duplicate suppression.

        Args:
            candidates: Raw candidate events.
            tracks: Active tracks (for timestamps).

        Returns:
            list[VisualEvent]: Events allowed to reach the reporter.
        """
        accepted: list[VisualEvent] = []
        now = self._latest_timestamp(tracks)
        window = self._config.events.duplicate_suppression_seconds
        for event in candidates:
            toggle = EVENT_TOGGLE_MAP.get(event.event_type)
            if toggle is not None and not self._config.is_event_enabled(toggle):
                continue
            key = (event.event_type, tuple(sorted(event.involved_track_ids)))
            last = self._last_event_at.get(key)
            if last is not None and now > 0.0 and (now - last) < window:
                continue
            if now > 0.0:
                self._last_event_at[key] = now
            accepted.append(event)
        return accepted

    @staticmethod
    def _latest_timestamp(tracks: list[TrackedObject]) -> float:
        """Return the newest observation time among tracks.

        Args:
            tracks: Active tracked objects.

        Returns:
            float: Maximum ``last_seen``, or ``0.0`` if empty.
        """
        if not tracks:
            return 0.0
        return max(track.last_seen for track in tracks)
