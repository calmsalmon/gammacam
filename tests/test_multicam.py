"""Multi-camera integration tests (simulated transport, no hardware).

Covers spec §14: registry identity/persistence, simultaneous
streams, concurrent recordings into one vault, per-camera metadata,
cross-camera search/export/playback, detection attribution,
disconnect/reconnect isolation, bounded queues.
"""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

from multicam.exceptions import DuplicateCameraError
from multicam.models import (
    ConnectionState,
    DetectionEvent,
    TransportKind,
)
from multicam.registry import CameraRegistry
from multicam.stream_manager import StreamManager
from multicam.transport import (
    PacketReassembler,
    SimulatedTransport,
    encode_packet,
)
from security.models import Argon2idParams
from security.vault_manager import VaultManager
from security.video_export import ExportStatus, export_recording
from storage.database_manager import DatabaseManager
from storage.models import SearchFilters
from storage.playback_manager import PlaybackManager
from storage.recording_indexer import RecordingIndexer
from storage.recording_search import RecordingSearch

FAST = Argon2idParams(time_cost=1, memory_cost_kib=8192, parallelism=1)
PASSWORD = "multicam vault password"


def _setup(
    tmp: str, drop_after: int | None = None, fragment_size: int | None = None
) -> tuple[VaultManager, DatabaseManager, RecordingIndexer, CameraRegistry, StreamManager]:
    tmp_path = Path(tmp)
    vdir = tmp_path / "vault"
    db = DatabaseManager(vdir / "database" / "recordings.db")
    db.initialize()
    indexer = RecordingIndexer(db, vdir)
    # Shared vault WITH indexer: finalized recordings index inline,
    # including from camera worker threads.
    vault = VaultManager(vdir, indexer=indexer)
    vault.create(PASSWORD, argon2id=FAST)
    registry = CameraRegistry(vdir / "cameras.json")
    transport = SimulatedTransport(
        width=160, height=120, fps=20.0,
        drop_after=drop_after, fragment_size=fragment_size,
    )
    manager = StreamManager(
        registry, vault, transport,
        queue_size=32, max_reconnect_attempts=3, reconnect_backoff_seconds=0.2,
    )
    return vault, db, indexer, registry, manager


class TestRegistry(unittest.TestCase):
    """Persistent identities and duplicate prevention."""

    def test_persistent_ids_across_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cameras.json"
            registry = CameraRegistry(path)
            first = registry.register("sim:porch", transport=TransportKind.SIMULATED)
            second = registry.register("sim:yard", transport=TransportKind.SIMULATED)
            self.assertEqual((first.camera_id, second.camera_id), ("camera_0", "camera_1"))

            reopened = CameraRegistry(path)
            again = reopened.register("sim:porch", transport=TransportKind.SIMULATED)
            self.assertEqual(again.camera_id, "camera_0")
            third = reopened.register("sim:gate", transport=TransportKind.SIMULATED)
            self.assertEqual(third.camera_id, "camera_2")

    def test_duplicate_strict_registration_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = CameraRegistry(Path(tmp) / "cameras.json")
            registry.register("sim:a")
            with self.assertRaises(DuplicateCameraError):
                registry.register_strict("sim:a")


class TestPacketReassembler(unittest.TestCase):
    """Fragmentation tolerance and gap detection."""

    def test_fragmented_packets_reassemble_in_order(self) -> None:
        reassembler = PacketReassembler()
        stream = b"".join(
            encode_packet(i, f"chunk-{i}".encode()) for i in range(5)
        )
        delivered: list[bytes] = []
        for i in range(0, len(stream), 7):
            delivered.extend(reassembler.feed(stream[i:i + 7]))
        self.assertEqual(
            [p.decode() for p in delivered],
            [f"chunk-{i}" for i in range(5)],
        )
        self.assertEqual(reassembler.gaps_detected, 0)

    def test_gap_detected_and_resyncs(self) -> None:
        reassembler = PacketReassembler()
        reassembler.feed(encode_packet(0, b"a"))
        delivered = reassembler.feed(encode_packet(3, b"d"))
        self.assertEqual(delivered, [b"d"])
        self.assertEqual(reassembler.gaps_detected, 1)


class TestConcurrentStreaming(unittest.TestCase):
    """§14: simultaneous streams, isolation, concurrent recording."""

    def test_two_cameras_stream_and_record_concurrently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, db, indexer, registry, manager = _setup(tmp)
            self.addCleanup(db.close)
            self.addCleanup(vault.lock)
            # Wire index-on-commit through a shared indexer vault:
            # per-camera vaults share the directory + indexer.
            registry.register("sim:porch", transport=TransportKind.SIMULATED)
            registry.register("sim:yard", transport=TransportKind.SIMULATED)
            manager.start_camera("camera_0")
            manager.start_camera("camera_1")
            self.assertTrue(manager.is_running("camera_0"))
            self.assertTrue(manager.is_running("camera_1"))

            results: dict[str, object] = {}

            def _record(camera_id: str) -> None:
                results[camera_id] = manager.record(camera_id, duration_seconds=3.0)

            threads = [
                threading.Thread(target=_record, args=(cid,))
                for cid in ("camera_0", "camera_1")
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60.0)
            # Index whatever finalized (commit path indexes via hook
            # only when vault has indexer; here recover indexes them).
            indexer.recover()
            search = RecordingSearch(db)
            cam0 = search.search(SearchFilters(camera_id="camera_0"))
            cam1 = search.search(SearchFilters(camera_id="camera_1"))
            self.assertEqual(cam0.total, 1, cam0)
            self.assertEqual(cam1.total, 1, cam1)
            self.assertNotEqual(
                cam0.items[0].recording_id, cam1.items[0].recording_id
            )
            for result in results.values():
                self.assertTrue(result.success, result.error)  # type: ignore[attr-defined]
            manager.stop_all()
            vault.lock()
            db.close()

    def test_disconnect_one_camera_leaves_other_running(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, db, _i, registry, manager = _setup(tmp, drop_after=15)
            registry.register("sim:a", transport=TransportKind.SIMULATED)
            registry.register("sim:b", transport=TransportKind.SIMULATED)
            manager.start_camera("camera_0")
            manager.start_camera("camera_1")
            time.sleep(2.5)  # camera_0 drops ~15 frames in, reconnects
            health_b = manager.health("camera_1")
            self.assertTrue(manager.is_running("camera_1"))
            self.assertGreater(health_b.frames_received, 0)
            manager.stop_all()
            vault.lock()
            db.close()

    def test_detection_sink_attribution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, db, _i, registry, manager = _setup(tmp)
            self.addCleanup(db.close)
            self.addCleanup(vault.lock)
            registry.register("sim:a", transport=TransportKind.SIMULATED)
            registry.register("sim:b", transport=TransportKind.SIMULATED)

            def sink(camera_id: str, block: bytes) -> list[DetectionEvent]:
                return [DetectionEvent(camera_id, "simulated_motion", time.time())]

            manager.set_detection_sink(sink)
            manager.start_camera("camera_0")
            manager.start_camera("camera_1")
            time.sleep(1.5)
            manager.stop_all()
            events0 = manager.events_for("camera_0")
            events1 = manager.events_for("camera_1")
            self.assertGreater(len(events0), 0)
            self.assertGreater(len(events1), 0)
            self.assertTrue(all(e.camera_id == "camera_0" for e in events0))
            self.assertTrue(all(e.camera_id == "camera_1" for e in events1))
            vault.lock()
            db.close()

    def test_cross_camera_search_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, db, indexer, registry, manager = _setup(tmp)
            self.addCleanup(db.close)
            self.addCleanup(vault.lock)
            registry.register("sim:a", transport=TransportKind.SIMULATED)
            registry.register("sim:b", transport=TransportKind.SIMULATED)
            manager.start_camera("camera_0")
            manager.start_camera("camera_1")
            threads = [
                threading.Thread(
                    target=manager.record, args=(cid,),
                    kwargs={"duration_seconds": 2.0}, daemon=True,
                )
                for cid in ("camera_0", "camera_1")
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60.0)
            manager.stop_all()
            indexer.recover()
            search = RecordingSearch(db)
            all_records = search.search(sort="newest")
            self.assertEqual(all_records.total, 2)
            for record in all_records.items:
                dest = Path(tmp) / f"{record.camera_id}.mkv"
                result = export_recording(vault, record.recording_id, dest)
                self.assertIs(result.status, ExportStatus.SUCCESS, result.error)
                self.assertTrue(dest.exists())
                self.assertGreater(dest.stat().st_size, 0)
            vault.lock()
            db.close()

    def test_indexing_from_worker_threads(self) -> None:
        """Regression: SQLite thread-binding must not break indexing
        from camera worker threads (found in live dual-camera run)."""
        with tempfile.TemporaryDirectory() as tmp:
            vault, db, indexer, registry, manager = _setup(tmp)
            registry.register("sim:a", transport=TransportKind.SIMULATED)
            registry.register("sim:b", transport=TransportKind.SIMULATED)
            manager.start_camera("camera_0")
            manager.start_camera("camera_1")
            threads = [
                threading.Thread(
                    target=manager.record, args=(cid,),
                    kwargs={"duration_seconds": 2.0}, daemon=True,
                )
                for cid in ("camera_0", "camera_1")
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60.0)
            manager.stop_all()
            # No recover(): the vault hook must have indexed inline.
            found = RecordingSearch(db).search()
            self.assertEqual(found.total, 2)
            vault.lock()
            db.close()

    def test_fragmented_transport_records_and_plays(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, db, indexer, registry, manager = _setup(
                tmp, fragment_size=8192
            )
            self.addCleanup(db.close)
            registry.register("sim:frag", transport=TransportKind.SIMULATED)
            manager.start_camera("camera_0")
            result = manager.record("camera_0", duration_seconds=2.0)
            manager.stop_all()
            self.assertTrue(result.success, result.error)
            assert result.recording_id
            # The vault hook indexes on commit; verify it landed.
            self.assertIsNotNone(db.get_recording(result.recording_id))
            frames: list[object] = []
            player = PlaybackManager(vault, db, frame_sink=frames.append)
            player.play(result.recording_id)
            final = player.wait(timeout=30.0)
            self.assertGreater(len(frames), 0, final.message)
            vault.lock()
            db.close()


if __name__ == "__main__":
    unittest.main()
