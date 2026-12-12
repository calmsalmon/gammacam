"""Tests for RuntimeConfig detection/event toggles.

Covers: default settings, category/event validation, runtime
enable/disable, global enable/disable controls, class-to-category
mapping, umbrella vehicle toggle, and thread-safe concurrent access.
"""

from __future__ import annotations

import threading
import unittest

from config.settings import (
    DEFAULT_DETECTION_CONFIG,
    DEFAULT_EVENT_CONFIG,
    RuntimeConfig,
    UnknownCategoryError,
    UnknownEventError,
)


class TestConfigurationDefaults(unittest.TestCase):
    """Default detection and event settings must match the spec."""

    def test_default_detection_settings(self) -> None:
        config = RuntimeConfig()
        settings = config.get_detection_settings()
        self.assertEqual(settings, DEFAULT_DETECTION_CONFIG)
        self.assertTrue(settings["people"])
        self.assertTrue(settings["vehicles"])
        self.assertFalse(settings["bicycles"])
        self.assertTrue(settings["packages"])

    def test_default_event_settings(self) -> None:
        config = RuntimeConfig()
        settings = config.get_event_settings()
        self.assertEqual(settings, DEFAULT_EVENT_CONFIG)
        self.assertTrue(settings["potential_package_theft"])
        self.assertTrue(settings["package_delivery"])

    def test_override_in_constructor(self) -> None:
        config = RuntimeConfig(
            detection_config={"bicycles": True, "people": False}
        )
        settings = config.get_detection_settings()
        self.assertTrue(settings["bicycles"])
        self.assertFalse(settings["people"])

    def test_unknown_override_key_rejected(self) -> None:
        with self.assertRaises(UnknownCategoryError):
            RuntimeConfig(detection_config={"helicopters": True})
        with self.assertRaises(UnknownEventError):
            RuntimeConfig(event_config={"earthquake": True})


class TestDetectionToggles(unittest.TestCase):
    """Individual detection toggles must work at runtime."""

    def test_set_detection_enabled(self) -> None:
        config = RuntimeConfig()
        config.set_detection_enabled("bicycles", True)
        self.assertTrue(config.is_detection_enabled("bicycles"))
        config.set_detection_enabled("people", False)
        self.assertFalse(config.is_detection_enabled("people"))

    def test_unknown_category_raises(self) -> None:
        config = RuntimeConfig()
        with self.assertRaises(UnknownCategoryError):
            config.set_detection_enabled("dragons", True)

    def test_is_class_enabled_respects_specific_toggle(self) -> None:
        config = RuntimeConfig()
        # Bicycles are OFF by default per the spec.
        self.assertFalse(config.is_class_enabled("bicycle"))
        config.set_detection_enabled("bicycles", True)
        self.assertTrue(config.is_class_enabled("bicycle"))

    def test_is_class_enabled_respects_vehicles_umbrella(self) -> None:
        config = RuntimeConfig()
        config.set_detection_enabled("vehicles", False)
        self.assertFalse(config.is_class_enabled("car"))
        self.assertFalse(config.is_class_enabled("truck"))
        # People are unaffected by the vehicles umbrella.
        self.assertTrue(config.is_class_enabled("person"))

    def test_is_class_enabled_unknown_class_defaults_true(self) -> None:
        config = RuntimeConfig()
        self.assertTrue(config.is_class_enabled("toaster"))

    def test_package_class_follows_packages_toggle(self) -> None:
        config = RuntimeConfig()
        # "box" belongs to the cardboard_boxes category; "parcel" to packages.
        self.assertTrue(config.is_class_enabled("box"))
        config.set_detection_enabled("cardboard_boxes", False)
        self.assertFalse(config.is_class_enabled("box"))
        self.assertTrue(config.is_class_enabled("parcel"))
        config.set_detection_enabled("packages", False)
        self.assertFalse(config.is_class_enabled("parcel"))


class TestEventToggles(unittest.TestCase):
    """Individual event toggles must work at runtime."""

    def test_set_event_enabled(self) -> None:
        config = RuntimeConfig()
        config.set_event_enabled("potential_package_theft", False)
        self.assertFalse(config.is_event_enabled("potential_package_theft"))
        # Disabling theft must not disable package delivery detection.
        self.assertTrue(config.is_event_enabled("package_delivery"))

    def test_unknown_event_raises(self) -> None:
        config = RuntimeConfig()
        with self.assertRaises(UnknownEventError):
            config.set_event_enabled("explosion", True)


class TestGlobalControls(unittest.TestCase):
    """Global enable/disable must not corrupt individual settings."""

    def test_disable_all_detections_then_enable_all(self) -> None:
        config = RuntimeConfig()
        config.disable_all_detections()
        self.assertFalse(any(config.get_detection_settings().values()))
        config.enable_all_detections()
        self.assertTrue(all(config.get_detection_settings().values()))

    def test_disable_all_events_then_enable_all(self) -> None:
        config = RuntimeConfig()
        config.disable_all_events()
        self.assertFalse(any(config.get_event_settings().values()))
        config.enable_all_events()
        self.assertTrue(all(config.get_event_settings().values()))

    def test_individual_setting_survives_global_toggle(self) -> None:
        config = RuntimeConfig()
        config.set_detection_enabled("people", False)
        config.enable_all_detections()
        self.assertTrue(config.is_detection_enabled("people"))
        config.set_detection_enabled("people", False)
        self.assertFalse(config.is_detection_enabled("people"))


class TestThreadSafety(unittest.TestCase):
    """Concurrent toggles must not raise or corrupt state."""

    def test_concurrent_toggles(self) -> None:
        config = RuntimeConfig()
        errors: list[Exception] = []

        def worker(category: str) -> None:
            try:
                for i in range(200):
                    config.set_detection_enabled(category, i % 2 == 0)
                    config.set_event_enabled("package_delivery", i % 2 == 0)
                    _ = config.get_detection_settings()
                    _ = config.get_event_settings()
            except Exception as err:  # noqa: BLE001 - collected for assert
                errors.append(err)

        threads = [
            threading.Thread(target=worker, args=(c,))
            for c in ("people", "cars", "packages")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        # Final state is whatever the last write left; just ensure
        # snapshots are well-formed.
        self.assertEqual(
            set(config.get_detection_settings()),
            set(DEFAULT_DETECTION_CONFIG),
        )


if __name__ == "__main__":
    unittest.main()
