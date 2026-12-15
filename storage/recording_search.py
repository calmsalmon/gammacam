"""Metadata-only recording search with filtering, sorting, paging.

Queries run entirely against SQLite indexes — no video is ever
decrypted to search for it.
"""

from __future__ import annotations

from storage.database_manager import DatabaseManager
from storage.models import (
    IndexedRecording,
    SearchFilters,
    SearchResult,
    SortOrder,
)

__all__ = ["RecordingSearch"]

# Whitelisted ORDER BY clauses (never interpolate user input).
_SORT_CLAUSES = {
    "newest": SortOrder.NEWEST_FIRST,
    "oldest": SortOrder.OLDEST_FIRST,
    "shortest": SortOrder.SHORTEST_FIRST,
    "longest": SortOrder.LONGEST_FIRST,
    "smallest": SortOrder.SMALLEST_FIRST,
    "largest": SortOrder.LARGEST_FIRST,
}


class RecordingSearch:
    """Searches the recording index.

    Args:
        db: Initialized database manager.
    """

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def search(
        self,
        filters: SearchFilters | None = None,
        sort: str = "newest",
        page: int = 1,
        page_size: int = 50,
    ) -> SearchResult:
        """Run a combined-filter search with pagination.

        Args:
            filters: Optional filter set (all conditions AND-ed;
                ``tags`` requires ALL listed tags).
            sort: One of ``newest|oldest|shortest|longest|smallest|largest``.
            page: 1-based page number.
            page_size: Items per page (1..1000).

        Returns:
            SearchResult: Page of matches plus total count.

        Raises:
            ValueError: For an unknown sort or invalid paging.
        """
        if sort not in _SORT_CLAUSES:
            raise ValueError(
                f"Unknown sort {sort!r}; expected one of "
                f"{', '.join(sorted(_SORT_CLAUSES))}"
            )
        if page < 1:
            raise ValueError("page must be >= 1")
        if not 1 <= page_size <= 1000:
            raise ValueError("page_size must be between 1 and 1000")
        active = filters or SearchFilters()
        where_sql, params = self._where_clause(active)
        order_sql = _SORT_CLAUSES[sort]
        offset = (page - 1) * page_size
        with self._db.lock:
            conn = self._db.connection
            total_row = conn.execute(
                f"SELECT COUNT(*) FROM recordings r {where_sql}", params
            ).fetchone()
            total = int(total_row[0])
            rows = conn.execute(
                f"SELECT r.* FROM recordings r {where_sql} "
                f"ORDER BY {order_sql} LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()
            items = tuple(
                self._db._row_to_record(  # noqa: SLF001 - same package
                    row, self._db._tags_for(row["recording_id"])  # noqa: SLF001
                )
                for row in rows
            )
        return SearchResult(
            items=items, total=total, page=page, page_size=page_size
        )

    @staticmethod
    def _where_clause(filters: SearchFilters) -> tuple[str, list[object]]:
        """Build a parameterized WHERE clause (with 'r.' alias).

        Args:
            filters: Active filters.

        Returns:
            tuple[str, list[object]]: SQL fragment (possibly empty)
                and bound parameters.
        """
        conditions: list[str] = []
        params: list[object] = []
        if filters.recording_id_contains:
            conditions.append("r.recording_id LIKE ?")
            params.append(f"%{filters.recording_id_contains}%")
        if filters.date_from:
            conditions.append("r.timestamp >= ?")
            params.append(filters.date_from)
        if filters.date_to:
            conditions.append("r.timestamp <= ?")
            params.append(filters.date_to)
        if filters.camera_id:
            conditions.append("r.camera_id = ?")
            params.append(filters.camera_id)
        if filters.event_type:
            conditions.append("r.event_type = ?")
            params.append(filters.event_type)
        if filters.min_duration is not None:
            conditions.append("r.duration_seconds >= ?")
            params.append(filters.min_duration)
        if filters.max_duration is not None:
            conditions.append("r.duration_seconds <= ?")
            params.append(filters.max_duration)
        if filters.min_file_size is not None:
            conditions.append("r.file_size >= ?")
            params.append(filters.min_file_size)
        if filters.max_file_size is not None:
            conditions.append("r.file_size <= ?")
            params.append(filters.max_file_size)
        # ALL-tags semantics: one EXISTS per required tag.
        for tag in filters.tags:
            normalized = tag.strip().lower()
            if not normalized:
                continue
            conditions.append(
                "EXISTS (SELECT 1 FROM recording_tags rt "
                "JOIN tags t ON t.tag_id = rt.tag_id "
                "WHERE rt.recording_id = r.recording_id AND t.name = ?)"
            )
            params.append(normalized)
        if not conditions:
            return "", params
        return "WHERE " + " AND ".join(conditions), params

    def get(self, recording_id: str) -> IndexedRecording | None:
        """Fetch one recording by full or prefix id.

        Args:
            recording_id: Full or prefix id.

        Returns:
            IndexedRecording | None: The row, or ``None``.
        """
        return self._db.get_recording(recording_id)
