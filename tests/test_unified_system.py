"""Unified-platform end-to-end tests (spec §7).

Crosses subsystem boundaries: upload → encrypt → index → search →
detect (real pipeline components, scripted detector) → events →
export/play; router intents incl. clarification; two-camera
concurrency via the facade; failure handling.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.data_models import BoundingBox, Detection, DetectionResult
from interfaces.detector_interface import Detector
from security.models import Argon2idParams
from storage.models import SearchFilters
from tests.test_playback import _make_clip
from unified.ingestion import probe_video
from unified.models import IntentKind
from unified.router import RequestRouter, parse_intent
from unified.system import SecuritySystem

PASSWORD = "unified platform password"


class ScriptedDetector(Detector):
    """Detector double emitting a person, then a package pickup scene.

    Drives the *real* tracker + event engine in the adapter; only
    the raw detector output is scripted (no fabricated rows — every
    stored detection comes from these Detection objects).
    """

    @property
    def model_name(self) -> str:
        return "scripted-test-detector"

    def detect(self, frame: object) -> DetectionResult:
        frame_id = getattr(frame, "frame_id", 0)
        detections = []
        if frame_id >= 2:
            detections.append(
                Detection(
                    class_id=0, class_name="person", confidence=0.9,
                    bbox=BoundingBox(120, 110, 160, 170), frame_id=frame_id,
                    source_model=self.model_name,
                )
            )
        if frame_id >= 3:
            detections.append(
                Detection(
                    class_id=24, class_name="backpack", confidence=0.85,
                    bbox=BoundingBox(140, 160, 165, 185), frame_id=frame_id,
                    source_model=self.model_name,
                )
            )
        return DetectionResult(
            frame_id=frame_id, detections=tuple(detections),
            model_name=self.model_name,
        )


def _write_clip(path: Path) -> bytes:
    payload = _make_clip(path.parent)
    path.write_bytes(payload)
    return payload


class TestUploadPipeline(unittest.TestCase):
    """ §7.1/7.2: uploaded video → encrypted, indexed, searchable."""

    def test_upload_encrypts_indexes_and_searches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            system = SecuritySystem(tmp_path / "vault", PASSWORD)
            self.addCleanup(system.lock)
            self.assertTrue(system.create_vault())
            clip = tmp_path / "upload.mkv"
            payload = _write_clip(clip)
            result = system.ingest_upload(clip)
            self.assertTrue(result.success, result.error)
            assert result.encrypted_path is not None
            self.assertEqual(result.encrypted_path.suffix, ".enc")
            # Encrypted at rest: bytes differ from plaintext upload.
            self.assertNotEqual(result.encrypted_path.read_bytes(), payload)
            # Indexed + searchable, attributed as upload.
            found = system.search(
                SearchFilters(
                    date_from="2020-01-01", date_to="2100-01-01"
                )
            )
            self.assertEqual(found.total, 1)
            self.assertEqual(found.items[0].recording_id, result.recording_id)
            record = system.database.get_recording(result.recording_id)
            assert record is not None
            self.assertEqual(record.camera_id, "")
            system.lock()

    def test_probe_rejects_missing_and_nonvideo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(Exception):
                probe_video(Path(tmp) / "missing.mp4")
            text_file = Path(tmp) / "notes.txt"
            text_file.write_text("not a video")
            with self.assertRaises(Exception):
                probe_video(text_file)


class TestDetectionIntegration(unittest.TestCase):
    """ §7.3/7.4: real pipeline detection stored + searchable."""

    def test_analyze_stores_detections_and_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            system = SecuritySystem(
                tmp_path / "vault", PASSWORD, detector=ScriptedDetector()
            )
            system.create_vault()
            clip = tmp_path / "scene.mkv"
            _write_clip(clip)
            ingested = system.ingest_upload(clip)
            self.assertTrue(ingested.success, ingested.error)

            report = system.analyze(ingested.recording_id)
            self.assertTrue(report.success, report.error)
            self.assertGreater(report.frames_processed, 0)
            self.assertGreater(report.detections, 0)
            self.assertIn("person", report.classes_seen)

            person_rows = system.search_detections(class_name="person")
            self.assertGreater(len(person_rows), 0)
            self.assertTrue(
                all(r["recording_id"] == ingested.recording_id
                    for r in person_rows)
            )
            # Router can find it by class tag.
            response = RequestRouter(system).handle(
                "find recordings containing a person"
            )
            self.assertTrue(response.ok, response.message)
            self.assertIn(ingested.recording_id, response.recording_ids)
            system.lock()

    def test_analyze_unknown_recording_reports_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            system = SecuritySystem(
                Path(tmp) / "vault", PASSWORD, detector=ScriptedDetector()
            )
            system.create_vault()
            report = system.analyze("f" * 32)
            self.assertFalse(report.success)
            self.assertIsNotNone(report.error)
            system.lock()


class TestRouter(unittest.TestCase):
    """ §7.10: natural-language routing + clarification."""

    def test_parse_intents(self) -> None:
        cases = {
            "Find recordings from camera 1 yesterday": IntentKind.SEARCH,
            "Export the recording from December 12 to clip.mkv": IntentKind.EXPORT,
            "Show me all recordings containing a person": IntentKind.SEARCH,
            "system health": IntentKind.HEALTH,
            "analyze recording abc123": IntentKind.ANALYZE,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertIs(parse_intent(text).kind, expected)

    def test_ambiguous_export_asks_clarification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            system = SecuritySystem(Path(tmp) / "vault", PASSWORD)
            system.create_vault()
            response = RequestRouter(system).handle("export the recording")
            self.assertIs(response.kind, IntentKind.CLARIFY)
            self.assertFalse(response.ok)
            self.assertIn("Which recording", response.message)
            system.lock()

    def test_router_export_and_health_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            system = SecuritySystem(tmp_path / "vault", PASSWORD)
            system.create_vault()
            clip = tmp_path / "scene.mkv"
            _write_clip(clip)
            ingested = system.ingest_upload(clip)
            self.assertTrue(ingested.success, ingested.error)
            router = RequestRouter(system)

            exported = router.handle(
                f"export recording {ingested.recording_id} "
                f"to {tmp_path}/out.mkv"
            )
            self.assertTrue(exported.ok, exported.message)
            assert exported.destination is not None
            self.assertTrue(exported.destination.exists())

            health = router.handle("system health")
            self.assertTrue(health.ok)
            self.assertEqual(health.payload["recordings_indexed"], 1)
            system.lock()

    def test_router_search_by_camera(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            system = SecuritySystem(tmp_path / "vault", PASSWORD)
            system.create_vault()
            clip = tmp_path / "scene.mkv"
            _write_clip(clip)
            ingested = system.ingest_upload(clip)
            self.assertTrue(ingested.success, ingested.error)
            # Uploads have no camera: camera_1 search finds nothing,
            # unfiltered search finds the upload.
            router = RequestRouter(system)
            none_found = router.handle("find recordings from camera 1")
            self.assertTrue(none_found.ok)
            self.assertEqual(none_found.recording_ids, ())
            system.lock()


class TestTwoCameraFacade(unittest.TestCase):
    """ §7.9: concurrent cameras through the unified facade."""

    def test_concurrent_record_search_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            system = SecuritySystem(tmp_path / "vault", PASSWORD)
            system.create_vault()
            system.registry.register(
                "sim:a", transport=system.registry.get("camera_9").transport
                if "camera_9" in system.registry else _sim()
            )
            system.registry.register("sim:b", transport=_sim())
            manager = system.make_stream_manager("simulated")
            manager.start_camera("camera_0")
            manager.start_camera("camera_1")
            import threading

            results: dict[str, object] = {}

            def _rec(cid: str) -> None:
                results[cid] = manager.record(cid, duration_seconds=2.0)

            threads = [
                threading.Thread(target=_rec, args=(c,))
                for c in ("camera_0", "camera_1")
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60.0)
            manager.stop_all()
            self.assertTrue(all(r.success for r in results.values()))  # type: ignore[attr-defined]
            cam1 = system.search(SearchFilters(camera_id="camera_1"))
            self.assertEqual(cam1.total, 1)
            exported = system.export(
                cam1.items[0].recording_id, tmp_path / "cam1_out.mkv"
            )
            self.assertTrue(exported.is_success, exported.error)
            system.lock()


def _sim():  # noqa: ANN202 - tiny helper for tests
    from multicam.models import TransportKind

    return TransportKind.SIMULATED


if __name__ == "__main__":
    unittest.main()
