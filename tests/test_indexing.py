"""Indexing tests: insertion, duplicates, migrations, recovery."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from security.models import Argon2idParams, RecordingMetadata
from security.vault_manager import VaultManager
from storage.database_manager import DatabaseManager
from storage.exceptions import DuplicateRecordingError
from storage.recording_indexer import RecordingIndexer, automatic_tags

FAST = Argon2idParams(time_cost=1, memory_cost_kib=8192, parallelism=1)
PASSWORD = "indexing vault password"


def _metadata(vault_id: str = "v" * 32, **overrides: object) -> RecordingMetadata:
    base: dict[str, object] = {
        "recording_id": "a" * 32,
        "vault_id": vault_id,
        "created_at": "2026-12-12T09:30:00+00:00",
        "duration_seconds": 10.0,
        "width": 1280,
        "height": 720,
        "fps": 10.2,
        "plaintext_size": 500_000,
        "ciphertext_size": 500_245,
        "chunk_count": 1,
        "frame_count": 102,
        "camera_index": 0,
        "codec": "libx264",
    }
    base.update(overrides)
    return RecordingMetadata(**base)  # type: ignore[arg-type]


class TestIndexing(unittest.TestCase):
    """Insertion and duplicate handling."""

    def test_insert_and_retrieve(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "recordings.db")
            db.initialize()
            indexer = RecordingIndexer(db, Path(tmp))
            stored = indexer.index_recording(_metadata())
            self.assertEqual(stored.camera_id, "camera_0")
            self.assertEqual(stored.file_size, 500_245)
            self.assertTrue(stored.is_verified)
            db.close()

    def test_duplicate_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "recordings.db")
            db.initialize()
            indexer = RecordingIndexer(db, Path(tmp))
            indexer.index_recording(_metadata())
            with self.assertRaises(DuplicateRecordingError):
                indexer.index_recording(_metadata())
            db.close()

    def test_auto_tags_are_truthful_only(self) -> None:
        tags = automatic_tags(_metadata(camera_index=2))
        self.assertIn("camera_2", tags)
        self.assertIn("morning", tags)  # 09:30 UTC
        self.assertIn("date_2026-12-12", tags)
        self.assertIn("recording_source", tags)
        for forbidden in ("person_detected", "vehicle_detected", "motion_detected"):
            self.assertNotIn(forbidden, tags)

    def test_auto_tags_applied_on_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "recordings.db")
            db.initialize()
            indexer = RecordingIndexer(db, Path(tmp))
            stored = indexer.index_recording(_metadata())
            self.assertIn("camera_0", stored.tags)
            self.assertIn("morning", stored.tags)
            db.close()


class TestMigrations(unittest.TestCase):
    """Schema versioning: fresh create, reopen, no data loss."""

    def test_fresh_database_schema_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "recordings.db"
            db = DatabaseManager(db_path)
            db.initialize()
            self.assertEqual(db.schema_version, 1)
            db.close()

    def test_reopen_preserves_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "recordings.db"
            db = DatabaseManager(db_path)
            db.initialize()
            RecordingIndexer(db, Path(tmp)).index_recording(_metadata())
            db.close()
            reopened = DatabaseManager(db_path)
            reopened.initialize()
            self.assertEqual(reopened.schema_version, 1)
            found = reopened.get_recording("a" * 32)
            self.assertIsNotNone(found)
            reopened.close()

    def test_tables_and_indexes_exist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "recordings.db"
            db = DatabaseManager(db_path)
            db.initialize()
            db.close()
            conn = sqlite3.connect(str(db_path))
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertTrue({"recordings", "tags", "recording_tags"} <= tables)
            indexes = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
            self.assertIn("idx_recordings_timestamp", indexes)
            conn.close()

    def test_foreign_keys_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "recordings.db")
            db.initialize()
            conn = db.connection
            self.assertEqual(
                conn.execute("PRAGMA foreign_keys").fetchone()[0], 1
            )
            db.close()


class TestRecovery(unittest.TestCase):
    """Orphan files, missing files, invalid metadata."""

    def _vault_with_recording(self, tmp: str) -> tuple[Path, RecordingMetadata]:
        vdir = Path(tmp) / "vault"
        vault = VaultManager(vdir)
        vault.create(PASSWORD, argon2id=FAST)
        clip = Path(tmp) / "clip.bin"
        clip.write_bytes(b"v" * 5000)
        meta = vault.store_recording(clip)
        vault.lock()
        return vdir, meta

    def test_recovers_orphaned_file_with_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vdir, meta = self._vault_with_recording(tmp)
            db = DatabaseManager(vdir / "database" / "recordings.db")
            db.initialize()
            indexer = RecordingIndexer(db, vdir)
            report = indexer.recover()
            self.assertEqual(len(report.orphaned_files), 1)
            self.assertEqual(report.missing_files, ())
            found = db.get_recording(meta.recording_id)
            self.assertIsNotNone(found)
            db.close()

    def test_reports_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vdir, meta = self._vault_with_recording(tmp)
            db = DatabaseManager(vdir / "database" / "recordings.db")
            db.initialize()
            indexer = RecordingIndexer(db, vdir)
            indexer.index_recording(meta)
            (vdir / "recordings" / f"recording_{meta.recording_id[:12]}.enc").unlink()
            report = indexer.recover()
            self.assertEqual(report.missing_files, (meta.recording_id,))
            db.close()

    def test_invalid_sidecar_reported_not_guessed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vdir, meta = self._vault_with_recording(tmp)
            sidecar = vdir / "metadata" / f"{meta.recording_id[:12]}.json"
            sidecar.write_text("{ not json", encoding="utf-8")
            db = DatabaseManager(vdir / "database" / "recordings.db")
            db.initialize()
            report = RecordingIndexer(db, vdir).recover()
            self.assertEqual(len(report.invalid_metadata), 1)
            self.assertIsNone(db.get_recording(meta.recording_id))
            db.close()

    def test_clean_vault_reports_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vdir, meta = self._vault_with_recording(tmp)
            db = DatabaseManager(vdir / "database" / "recordings.db")
            db.initialize()
            indexer = RecordingIndexer(db, vdir)
            indexer.index_recording(meta)
            report = indexer.recover()
            self.assertTrue(report.is_clean, report)
            db.close()


if __name__ == "__main__":
    unittest.main()
