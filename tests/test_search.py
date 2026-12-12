"""Search tests: filters, sorts, pagination, combined queries."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from storage.database_manager import DatabaseManager
from storage.models import IndexedRecording, SearchFilters
from storage.recording_search import RecordingSearch
from storage.tag_manager import TagManager


def _record(
    rid: str,
    ts: str,
    camera: str = "camera_0",
    duration: float = 10.0,
    size: int = 1000,
    event: str = "",
) -> IndexedRecording:
    return IndexedRecording(
        recording_id=rid,
        filename=f"recording_{rid[:12]}.enc",
        storage_path=f"recordings/recording_{rid[:12]}.enc",
        timestamp=ts,
        duration_seconds=duration,
        camera_id=camera,
        file_size=size,
        event_type=event,
        created_at=ts,
    )


class TestSearch(unittest.TestCase):
    """Metadata-only search behavior."""

    def _setup(self, tmp: str) -> tuple[DatabaseManager, RecordingSearch]:
        db = DatabaseManager(Path(tmp) / "recordings.db")
        db.initialize()
        db.insert_recording(_record("a" * 32, "2026-12-12T09:00:00", duration=5, size=500))
        db.insert_recording(_record("b" * 32, "2026-12-12T15:00:00", camera="camera_1", duration=20, size=2000, event="vehicle"))
        db.insert_recording(_record("c" * 32, "2026-12-13T09:00:00", duration=10, size=1000))
        tags = TagManager(db)
        tags.add_tags("a" * 32, ["motion_detected", "review"])
        tags.add_tag("b" * 32, "motion_detected")
        return db, RecordingSearch(db)

    def test_date_range_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, search = self._setup(tmp)
            result = search.search(
                SearchFilters(
                    date_from="2026-12-12T00:00:00",
                    date_to="2026-12-12T23:59:59",
                )
            )
            self.assertEqual(result.total, 2)
            db.close()

    def test_camera_and_event_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, search = self._setup(tmp)
            by_camera = search.search(SearchFilters(camera_id="camera_1"))
            self.assertEqual(by_camera.total, 1)
            by_event = search.search(SearchFilters(event_type="vehicle"))
            self.assertEqual(by_event.total, 1)
            db.close()

    def test_multiple_tags_require_all(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, search = self._setup(tmp)
            both = search.search(
                SearchFilters(tags=("motion_detected", "review"))
            )
            self.assertEqual(both.total, 1)
            self.assertEqual(both.items[0].recording_id, "a" * 32)
            db.close()

    def test_duration_and_size_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, search = self._setup(tmp)
            long_only = search.search(SearchFilters(min_duration=15.0))
            self.assertEqual(long_only.total, 1)
            small = search.search(SearchFilters(max_file_size=900))
            self.assertEqual(small.total, 1)
            db.close()

    def test_combined_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, search = self._setup(tmp)
            result = search.search(
                SearchFilters(
                    date_from="2026-12-12T00:00:00",
                    date_to="2026-12-12T23:59:59",
                    camera_id="camera_0",
                    tags=("motion_detected",),
                ),
                sort="newest",
            )
            self.assertEqual(result.total, 1)
            self.assertEqual(result.items[0].recording_id, "a" * 32)
            db.close()

    def test_sort_orders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, search = self._setup(tmp)
            newest = search.search(sort="newest")
            self.assertEqual(newest.items[0].recording_id, "c" * 32)
            oldest = search.search(sort="oldest")
            self.assertEqual(oldest.items[0].recording_id, "a" * 32)
            shortest = search.search(sort="shortest")
            self.assertEqual(shortest.items[0].recording_id, "a" * 32)
            largest = search.search(sort="largest")
            self.assertEqual(largest.items[0].recording_id, "b" * 32)
            db.close()

    def test_pagination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, search = self._setup(tmp)
            page1 = search.search(page=1, page_size=2)
            page2 = search.search(page=2, page_size=2)
            self.assertEqual(page1.total, 3)
            self.assertEqual(len(page1.items), 2)
            self.assertEqual(len(page2.items), 1)
            self.assertEqual(page1.total_pages, 2)
            ids = {r.recording_id for r in page1.items + page2.items}
            self.assertEqual(len(ids), 3)
            db.close()

    def test_invalid_sort_and_paging_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, search = self._setup(tmp)
            with self.assertRaises(ValueError):
                search.search(sort="random")
            with self.assertRaises(ValueError):
                search.search(page=0)
            with self.assertRaises(ValueError):
                search.search(page_size=0)
            db.close()


if __name__ == "__main__":
    unittest.main()
