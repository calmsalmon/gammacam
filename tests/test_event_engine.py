"""Tests for Layer 4 event intelligence.

Covers: package monitoring records, delivery events, person-package
approaches, pickup observations, the potential-package-theft rule
sequence (including occlusion grace and insufficient-evidence
suppression), duplicate suppression, unattended packages, entry/exit
events, and independent event toggles.
"""

from __future__ import annotations

import unittest

from config.settings import EventSettings, RuntimeConfig
from core.data_models import TrackedObject
from events.event_engine import EventEngine


def _track(
    track_id: int,
    class_name: str,
    x: float,
    y: float,
    first_seen: float,
    last_seen: float,
) -> TrackedObject:
    from core.data_models import BoundingBox

    bbox = BoundingBox(x, y, x + 40.0, y + 60.0)
    return TrackedObject(
        track_id=track_id,
        class_name=class_name,
        confidence=0.9,
        bbox=bbox,
        center=bbox.center,
        first_seen=first_seen,
        last_seen=last_seen,
        position_history=[(last_seen, bbox.center)],
        is_active=True,
        frame_count=3,
    )


def _engine(
    unattended: float = 60.0, grace: float = 3.0
) -> tuple[RuntimeConfig, EventEngine]:
    config = RuntimeConfig(
        events=EventSettings(
            unattended_seconds=unattended,
            disappearance_grace_seconds=grace,
        )
    )
    return config, EventEngine(config)


class TestPackageMonitoring(unittest.TestCase):
    """Package records track first/last sightings and movement."""

    def test_delivery_event_on_first_appearance(self) -> None:
        _, engine = _engine()
        events = engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        types = [e.event_type for e in events]
        self.assertIn("package_delivery", types)

    def test_package_record_tracks_displacement(self) -> None:
        _, engine = _engine()
        engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        engine.process([_track(1, "box", 180, 100, 0.0, 1.0)])
        record = engine.monitor.get_record(1)
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record.displacement_px, 80.0)
        self.assertEqual(record.first_detected_at, 0.0)
        self.assertEqual(record.last_detected_at, 1.0)

    def test_missing_package_flagged(self) -> None:
        _, engine = _engine()
        engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        engine.process([])
        record = engine.monitor.get_record(1)
        self.assertIsNotNone(record)
        assert record is not None
        self.assertTrue(record.is_missing)
        self.assertEqual(record.disappeared_at, 0.0)


class TestInteractions(unittest.TestCase):
    """Person-package approach and pickup observations."""

    def test_person_approaching_package(self) -> None:
        _, engine = _engine()
        engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        events = engine.process(
            [
                _track(1, "box", 100, 100, 0.0, 1.0),
                _track(2, "person", 130, 110, 1.0, 1.0),
            ]
        )
        types = [e.event_type for e in events]
        self.assertIn("person_approaching_package", types)

    def test_distant_person_no_approach(self) -> None:
        _, engine = _engine()
        engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        events = engine.process(
            [
                _track(1, "box", 100, 100, 0.0, 1.0),
                _track(2, "person", 500, 400, 1.0, 1.0),
            ]
        )
        types = [e.event_type for e in events]
        self.assertNotIn("person_approaching_package", types)


class TestPackageTheftLogic(unittest.TestCase):
    """The five-step potential theft sequence."""

    def test_full_sequence_generates_event(self) -> None:
        _, engine = _engine()
        # 1. package appears
        engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        # 2. person approaches
        engine.process(
            [
                _track(1, "box", 100, 100, 0.0, 1.0),
                _track(2, "person", 130, 110, 1.0, 1.0),
            ]
        )
        # 3+4. package moves with person nearby (theft fires here on
        # movement), then disappears.
        move_events = engine.process(
            [
                _track(1, "box", 160, 115, 0.0, 2.0),
                _track(2, "person", 165, 120, 1.0, 2.0),
            ]
        )
        events = engine.process([_track(2, "person", 170, 125, 1.0, 10.0)])
        all_events = move_events + events
        types = [e.event_type for e in all_events]
        self.assertIn("potential_package_theft", types)
        theft = next(
            e for e in all_events if e.event_type == "potential_package_theft"
        )
        self.assertIn(2, theft.involved_track_ids)
        self.assertGreaterEqual(theft.confidence, 0.0)
        self.assertLessEqual(theft.confidence, 1.0)

    def test_pickup_alone_not_theft(self) -> None:
        _, engine = _engine()
        engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        engine.process(
            [
                _track(1, "box", 100, 100, 0.0, 1.0),
                _track(2, "person", 130, 110, 1.0, 1.0),
            ]
        )
        # Package moves a little (pickup-like) but stays present.
        events = engine.process(
            [
                _track(1, "box", 115, 105, 0.0, 2.0),
                _track(2, "person", 120, 110, 1.0, 2.0),
            ]
        )
        # Displacement 15px < pickup threshold: no theft, may be pickup.
        types = [e.event_type for e in events]
        self.assertNotIn("potential_package_theft", types)

    def test_no_person_no_theft(self) -> None:
        _, engine = _engine()
        engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        # Package disappears with nobody around.
        events = engine.process([])
        types = [e.event_type for e in events]
        self.assertNotIn("potential_package_theft", types)

    def test_occlusion_grace_suppresses_event(self) -> None:
        _, engine = _engine(grace=5.0)
        engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        engine.process(
            [
                _track(1, "box", 100, 100, 0.0, 1.0),
                _track(2, "person", 130, 110, 1.0, 1.0),
            ]
        )
        # Package briefly missing (1s < grace) with tiny displacement.
        events = engine.process([_track(2, "person", 135, 115, 1.0, 2.0)])
        types = [e.event_type for e in events]
        self.assertNotIn("potential_package_theft", types)


class TestSuppressionAndToggles(unittest.TestCase):
    """Duplicate suppression and independent event toggles."""

    def test_duplicate_events_suppressed(self) -> None:
        _, engine = _engine()
        engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        first = engine.process(
            [
                _track(1, "box", 100, 100, 0.0, 1.0),
                _track(2, "person", 130, 110, 1.0, 1.0),
            ]
        )
        second = engine.process(
            [
                _track(1, "box", 100, 100, 0.0, 2.0),
                _track(2, "person", 130, 110, 1.0, 2.0),
            ]
        )
        approaches_first = [
            e for e in first if e.event_type == "person_approaching_package"
        ]
        approaches_second = [
            e for e in second if e.event_type == "person_approaching_package"
        ]
        self.assertEqual(len(approaches_first), 1)
        self.assertEqual(len(approaches_second), 0)

    def test_event_toggle_independent_of_detection(self) -> None:
        config, engine = _engine()
        config.set_event_enabled("package_delivery", False)
        events = engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        types = [e.event_type for e in events]
        self.assertNotIn("package_delivery", types)
        # Package is still monitored.
        self.assertIsNotNone(engine.monitor.get_record(1))

    def test_disable_all_events_suppresses_all(self) -> None:
        config, engine = _engine()
        config.disable_all_events()
        engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        events = engine.process(
            [
                _track(1, "box", 100, 100, 0.0, 1.0),
                _track(2, "person", 130, 110, 1.0, 1.0),
            ]
        )
        self.assertEqual(events, [])


class TestEntryExitAndUnattended(unittest.TestCase):
    """Person/vehicle entry-exit and unattended package events."""

    def test_person_entry_event(self) -> None:
        _, engine = _engine()
        events = engine.process([_track(5, "person", 100, 100, 0.0, 0.0)])
        types = [e.event_type for e in events]
        self.assertIn("person_entry", types)

    def test_vehicle_entry_event(self) -> None:
        _, engine = _engine()
        events = engine.process([_track(5, "car", 100, 100, 0.0, 0.0)])
        types = [e.event_type for e in events]
        self.assertIn("vehicle_entry", types)

    def test_unattended_package_event(self) -> None:
        _, engine = _engine(unattended=10.0)
        engine.process([_track(1, "box", 100, 100, 0.0, 0.0)])
        events = engine.process([_track(1, "box", 100, 100, 0.0, 11.0)])
        types = [e.event_type for e in events]
        self.assertIn("unattended_package", types)


if __name__ == "__main__":
    unittest.main()
