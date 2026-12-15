"""Tagging tests: add/remove/rename/multi/by-tag (metadata only)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from storage.database_manager import DatabaseManager
from storage.exceptions import TagNotFoundError
from storage.models import IndexedRecording
from storage.tag_manager import TagManager


def _record(rid: str, ts: str = "2026-12-12T09:00:00") -> IndexedRecording:
    return IndexedRecording(
        recording_id=rid,
        filename=f"recording_{rid[:12]}.enc",
        storage_path=f"recordings/recording_{rid[:12]}.enc",
        timestamp=ts,
        duration_seconds=10.0,
        camera_id="camera_0",
        file_size=1000,
        created_at=ts,
    )


class TestTagging(unittest.TestCase):
    """Tag lifecycle against the SQLite index."""

    def _setup(self, tmp: str) -> tuple[DatabaseManager, TagManager]:
        db = DatabaseManager(Path(tmp) / "recordings.db")
        db.initialize()
        db.insert_recording(_record("a" * 32))
        db.insert_recording(_record("b" * 32, "2026-12-12T10:00:00"))
        return db, TagManager(db)

    def test_add_and_list_tags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, tags = self._setup(tmp)
            tags.add_tag("a" * 32, "Review")
            tags.add_tag("a" * 32, "important")
            self.assertEqual(tags.list_tags(), ["important", "review"])
            self.assertEqual(
                tags.tags_for("a" * 32), ("important", "review")
            )
            db.close()

    def test_multiple_tags_and_by_tag_query(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, tags = self._setup(tmp)
            tags.add_tags("a" * 32, ["x", "y"])
            tags.add_tag("b" * 32, "x")
            in_x = tags.recordings_for_tag("x")
            self.assertEqual(len(in_x), 2)
            self.assertEqual(len(tags.recordings_for_tag("y")), 1)
            db.close()

    def test_remove_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, tags = self._setup(tmp)
            tags.add_tag("a" * 32, "temp")
            self.assertTrue(tags.remove_tag("a" * 32, "temp"))
            self.assertFalse(tags.remove_tag("a" * 32, "temp"))
            db.close()

    def test_rename_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, tags = self._setup(tmp)
            tags.add_tag("a" * 32, "old-name")
            tags.rename_tag("old-name", "new-name")
            self.assertEqual(tags.list_tags(), ["new-name"])
            self.assertEqual(tags.tags_for("a" * 32), ("new-name",))
            db.close()

    def test_rename_missing_tag_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, tags = self._setup(tmp)
            with self.assertRaises(TagNotFoundError):
                tags.rename_tag("nope", "other")
            db.close()

    def test_tag_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, tags = self._setup(tmp)
            tags.add_tag("a" * 32, "  Mixed Case ")
            self.assertEqual(tags.list_tags(), ["mixed case"])
            db.close()

    def test_empty_tag_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, tags = self._setup(tmp)
            with self.assertRaises(ValueError):
                tags.add_tag("a" * 32, "   ")
            db.close()


if __name__ == "__main__":
    unittest.main()
