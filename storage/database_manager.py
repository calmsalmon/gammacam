"""SQLite-backed recording index (metadata only — never keys/video).

The database lives inside the vault (``database/recordings.db``) so
it travels with the encrypted recordings.  Schema versioning uses
``PRAGMA user_version``; migrations only ever *add* (existing tables
are never dropped or recreated).  All writes run in transactions.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path

from storage.exceptions import StorageError
from storage.models import IndexedRecording

__all__ = ["DatabaseManager", "SCHEMA_VERSION"]

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 2

_SCHEMA_V2_ADDITIONS = """
CREATE TABLE IF NOT EXISTS detections (
    detection_id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id TEXT NOT NULL
        REFERENCES recordings(recording_id) ON DELETE CASCADE,
    camera_id TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    class_name TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    track_id INTEGER,
    frame_index INTEGER NOT NULL DEFAULT 0,
    timestamp_seconds REAL NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_detections_recording
    ON detections(recording_id);
CREATE INDEX IF NOT EXISTS idx_detections_kind
    ON detections(kind);
CREATE INDEX IF NOT EXISTS idx_detections_class
    ON detections(class_name);
CREATE INDEX IF NOT EXISTS idx_detections_camera
    ON detections(camera_id);
"""

_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS recordings (
    recording_id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    storage_path TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    duration_seconds REAL NOT NULL DEFAULT 0,
    camera_id TEXT NOT NULL DEFAULT '',
    file_size INTEGER NOT NULL DEFAULT 0,
    encryption_algorithm TEXT NOT NULL DEFAULT 'AES-256-GCM',
    encryption_version INTEGER NOT NULL DEFAULT 1,
    verification_status TEXT NOT NULL DEFAULT 'verified',
    description TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tags (
    tag_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS recording_tags (
    recording_id TEXT NOT NULL
        REFERENCES recordings(recording_id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(tag_id) ON DELETE CASCADE,
    PRIMARY KEY (recording_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_recordings_timestamp
    ON recordings(timestamp);
CREATE INDEX IF NOT EXISTS idx_recordings_camera
    ON recordings(camera_id);
CREATE INDEX IF NOT EXISTS idx_recordings_event
    ON recordings(event_type);
CREATE INDEX IF NOT EXISTS idx_recordings_created
    ON recordings(created_at);
CREATE INDEX IF NOT EXISTS idx_rt_tag ON recording_tags(tag_id);
"""


class DatabaseManager:
    """Owns the SQLite index connection for one vault.

    Args:
        db_path: Path to ``recordings.db`` (created on first use).
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # -- Lifecycle ---------------------------------------------------------------

    @property
    def db_path(self) -> Path:
        """Return the database file path."""
        return self._db_path

    def initialize(self) -> None:
        """Open the database, creating/migrating the schema as needed."""
        with self._lock:
            if self._conn is not None:
                return
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            # check_same_thread=False: multi-camera workers index from
            # their own threads; every access is serialized by this
            # manager's RLock, which provides the thread safety.
            conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            version = int(
                conn.execute("PRAGMA user_version").fetchone()[0]
            )
            if version > SCHEMA_VERSION:
                conn.close()
                raise StorageError(
                    f"Database schema v{version} is newer than this "
                    f"code supports (v{SCHEMA_VERSION}); upgrade the app"
                )
            if version < SCHEMA_VERSION:
                self._migrate(conn, version)
            self._conn = conn
            logger.info("Recording index ready: %s", self._db_path)

    @staticmethod
    def _migrate(conn: sqlite3.Connection, from_version: int) -> None:
        """Apply additive migrations up to :data:`SCHEMA_VERSION`.

        Args:
            conn: Open connection.
            from_version: Current ``user_version``.
        """
        if from_version < 1:
            conn.executescript(_SCHEMA_V1)
            from_version = 1
        if from_version < 2:
            # v2 (additive): detections table + recordings.source.
            conn.executescript(_SCHEMA_V2_ADDITIONS)
            columns = {
                str(r[1])
                for r in conn.execute("PRAGMA table_info(recordings)")
            }
            if "source" not in columns:
                conn.execute(
                    "ALTER TABLE recordings "
                    "ADD COLUMN source TEXT NOT NULL DEFAULT ''"
                )
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
            logger.info("Database migrated to schema v%d", SCHEMA_VERSION)

    def close(self) -> None:
        """Close the connection.  Safe to call repeatedly."""
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> DatabaseManager:
        """Initialize on context entry."""
        self.initialize()
        return self

    def __exit__(self, *exc: object) -> None:
        """Close on context exit."""
        self.close()

    @property
    def schema_version(self) -> int:
        """Return the on-disk schema version (0 when uninitialized)."""
        with self._lock:
            self._require_open()
            assert self._conn is not None
            return int(
                self._conn.execute("PRAGMA user_version").fetchone()[0]
            )

    # -- Recording rows ------------------------------------------------------------

    def insert_recording(self, record: IndexedRecording) -> None:
        """Insert one recording row inside a transaction.

        Args:
            record: Row to insert (tags are stored separately).

        Raises:
            DuplicateRecordingError: If the id already exists.
        """
        from storage.exceptions import DuplicateRecordingError

        with self._lock:
            self._require_open()
            assert self._conn is not None
            try:
                with self._conn:
                    self._conn.execute(
                        """
                        INSERT INTO recordings (
                            recording_id, filename, storage_path, timestamp,
                            duration_seconds, camera_id, file_size,
                            encryption_algorithm, encryption_version,
                            verification_status, description, event_type,
                            created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record.recording_id, record.filename,
                            record.storage_path, record.timestamp,
                            record.duration_seconds, record.camera_id,
                            record.file_size, record.encryption_algorithm,
                            record.encryption_version,
                            record.verification_status, record.description,
                            record.event_type, record.created_at,
                        ),
                    )
            except sqlite3.IntegrityError as err:
                raise DuplicateRecordingError(
                    f"Recording {record.recording_id[:12]} is already indexed"
                ) from err

    def get_recording(self, recording_id: str) -> IndexedRecording | None:
        """Fetch one recording (full or prefix id) with its tags.

        Args:
            recording_id: Full or unique prefix.

        Returns:
            IndexedRecording | None: The row, or ``None``.
        """
        with self._lock:
            self._require_open()
            assert self._conn is not None
            row = self._conn.execute(
                """
                SELECT * FROM recordings
                WHERE recording_id = ? OR recording_id LIKE ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (recording_id, recording_id + "%"),
            ).fetchone()
            if row is None:
                return None
            return self._row_to_record(row, self._tags_for(row["recording_id"]))

    def recording_exists(self, recording_id: str) -> bool:
        """Return True when the id is indexed."""
        return self.get_recording(recording_id) is not None

    def all_recording_ids(self) -> list[str]:
        """Return every indexed recording id."""
        with self._lock:
            self._require_open()
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT recording_id FROM recordings"
            ).fetchall()
            return [str(r[0]) for r in rows]

    def delete_recording(self, recording_id: str) -> bool:
        """Delete a recording row (tags cascade).

        Args:
            recording_id: Full or prefix id.

        Returns:
            bool: Whether a row was deleted.
        """
        with self._lock:
            self._require_open()
            assert self._conn is not None
            record = self.get_recording(recording_id)
            if record is None:
                return False
            with self._conn:
                self._conn.execute(
                    "DELETE FROM recordings WHERE recording_id = ?",
                    (record.recording_id,),
                )
            return True

    def set_description(self, recording_id: str, description: str) -> bool:
        """Update a recording's description.

        Args:
            recording_id: Full or prefix id.
            description: New description text.

        Returns:
            bool: Whether a row was updated.
        """
        with self._lock:
            self._require_open()
            assert self._conn is not None
            record = self.get_recording(recording_id)
            if record is None:
                return False
            with self._conn:
                self._conn.execute(
                    "UPDATE recordings SET description = ? "
                    "WHERE recording_id = ?",
                    (description, record.recording_id),
                )
            return True

    def set_event_type(self, recording_id: str, event_type: str) -> bool:
        """Update a recording's event classification.

        Args:
            recording_id: Full or prefix id.
            event_type: New classification (domain-owned, e.g. by a
                future CV module — never guessed here).

        Returns:
            bool: Whether a row was updated.
        """
        with self._lock:
            self._require_open()
            assert self._conn is not None
            record = self.get_recording(recording_id)
            if record is None:
                return False
            with self._conn:
                self._conn.execute(
                    "UPDATE recordings SET event_type = ? "
                    "WHERE recording_id = ?",
                    (event_type, record.recording_id),
                )
            return True

    # -- Tags ------------------------------------------------------------------------

    def get_or_create_tag(self, name: str) -> int:
        """Return the id of a tag, creating it when absent.

        Args:
            name: Tag name (normalized: stripped, lowercased).

        Returns:
            int: Tag id.
        """
        normalized = _normalize_tag(name)
        with self._lock:
            self._require_open()
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "INSERT OR IGNORE INTO tags(name) VALUES (?)",
                    (normalized,),
                )
                row = self._conn.execute(
                    "SELECT tag_id FROM tags WHERE name = ?", (normalized,)
                ).fetchone()
            return int(row[0])

    def attach_tag(self, recording_id: str, tag_name: str) -> None:
        """Link one tag to one recording (idempotent).

        Args:
            recording_id: Full or prefix id.
            tag_name: Tag name.
        """
        normalized = _normalize_tag(tag_name)
        with self._lock:
            self._require_open()
            assert self._conn is not None
            record = self.get_recording(recording_id)
            if record is None:
                from storage.exceptions import RecordingNotFoundError

                raise RecordingNotFoundError(
                    f"No indexed recording matches {recording_id!r}"
                )
            tag_id = self.get_or_create_tag(normalized)
            with self._conn:
                self._conn.execute(
                    "INSERT OR IGNORE INTO recording_tags"
                    " (recording_id, tag_id) VALUES (?, ?)",
                    (record.recording_id, tag_id),
                )

    def detach_tag(self, recording_id: str, tag_name: str) -> bool:
        """Remove one tag link from a recording.

        Args:
            recording_id: Full or prefix id.
            tag_name: Tag name.

        Returns:
            bool: Whether a link was removed.
        """
        normalized = _normalize_tag(tag_name)
        with self._lock:
            self._require_open()
            assert self._conn is not None
            record = self.get_recording(recording_id)
            if record is None:
                return False
            with self._conn:
                cursor = self._conn.execute(
                    """
                    DELETE FROM recording_tags WHERE recording_id = ?
                    AND tag_id = (SELECT tag_id FROM tags WHERE name = ?)
                    """,
                    (record.recording_id, normalized),
                )
            return cursor.rowcount > 0

    def rename_tag(self, old_name: str, new_name: str) -> None:
        """Rename a tag globally.

        Args:
            old_name: Existing tag name.
            new_name: Replacement name.

        Raises:
            TagNotFoundError: If the old tag does not exist.
            StorageError: If the new name is already taken.
        """
        old = _normalize_tag(old_name)
        new = _normalize_tag(new_name)
        with self._lock:
            self._require_open()
            assert self._conn is not None
            exists = self._conn.execute(
                "SELECT 1 FROM tags WHERE name = ?", (old,)
            ).fetchone()
            if exists is None:
                from storage.exceptions import TagNotFoundError

                raise TagNotFoundError(f"No tag named {old!r}")
            try:
                with self._conn:
                    self._conn.execute(
                        "UPDATE tags SET name = ? WHERE name = ?", (new, old)
                    )
            except sqlite3.IntegrityError as err:
                raise StorageError(
                    f"Tag {new!r} already exists; rename refused"
                ) from err

    def delete_tag(self, name: str) -> bool:
        """Delete a tag and all its links.

        Args:
            name: Tag name.

        Returns:
            bool: Whether the tag existed.
        """
        normalized = _normalize_tag(name)
        with self._lock:
            self._require_open()
            assert self._conn is not None
            with self._conn:
                cursor = self._conn.execute(
                    "DELETE FROM tags WHERE name = ?", (normalized,)
                )
            return cursor.rowcount > 0

    def list_tags(self) -> list[str]:
        """Return all tag names, alphabetically."""
        with self._lock:
            self._require_open()
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT name FROM tags ORDER BY name"
            ).fetchall()
            return [str(r[0]) for r in rows]

    def recordings_for_tag(self, tag_name: str) -> list[IndexedRecording]:
        """Return recordings carrying a tag, newest first.

        Args:
            tag_name: Tag name.

        Returns:
            list[IndexedRecording]: Matching recordings.
        """
        normalized = _normalize_tag(tag_name)
        with self._lock:
            self._require_open()
            assert self._conn is not None
            rows = self._conn.execute(
                """
                SELECT r.* FROM recordings r
                JOIN recording_tags rt ON rt.recording_id = r.recording_id
                JOIN tags t ON t.tag_id = rt.tag_id
                WHERE t.name = ?
                ORDER BY r.timestamp DESC, r.created_at DESC
                """,
                (normalized,),
            ).fetchall()
            return [
                self._row_to_record(row, self._tags_for(row["recording_id"]))
                for row in rows
            ]

    # -- Detections (v2) -------------------------------------------------------------

    def insert_detections(self, rows: list[dict[str, object]]) -> int:
        """Insert detection/event rows for one recording (transactional).

        Args:
            rows: Dicts with keys recording_id, camera_id, source,
                kind, class_name, confidence, track_id, frame_index,
                timestamp_seconds, description, created_at.

        Returns:
            int: Number of rows inserted.
        """
        if not rows:
            return 0
        with self._lock:
            self._require_open()
            assert self._conn is not None
            with self._conn:
                self._conn.executemany(
                    """
                    INSERT INTO detections (
                        recording_id, camera_id, source, kind, class_name,
                        confidence, track_id, frame_index,
                        timestamp_seconds, description, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            r["recording_id"], r.get("camera_id", ""),
                            r.get("source", ""), r["kind"],
                            r.get("class_name", ""),
                            float(r.get("confidence", 0.0) or 0.0),
                            r.get("track_id"), int(r.get("frame_index", 0)),
                            float(r.get("timestamp_seconds", 0.0) or 0.0),
                            r.get("description", ""), r["created_at"],
                        )
                        for r in rows
                    ],
                )
            return len(rows)

    def detections_for_recording(self, recording_id: str) -> list[sqlite3.Row]:
        """Return all detection rows for one recording, in frame order.

        Args:
            recording_id: Full or prefix id.
        """
        with self._lock:
            self._require_open()
            assert self._conn is not None
            record = self.get_recording(recording_id)
            if record is None:
                return []
            return list(
                self._conn.execute(
                    "SELECT * FROM detections WHERE recording_id = ? "
                    "ORDER BY frame_index, detection_id",
                    (record.recording_id,),
                ).fetchall()
            )

    def search_detections(
        self,
        class_name: str = "",
        camera_id: str = "",
        kind: str = "",
    ) -> list[sqlite3.Row]:
        """Search detections by class/camera/kind (metadata only).

        Args:
            class_name: Exact class (e.g. ``person``), empty = any.
            camera_id: Exact camera, empty = any.
            kind: ``detection`` or ``event``, empty = any.

        Returns:
            list[sqlite3.Row]: Matching rows, newest last.
        """
        with self._lock:
            self._require_open()
            assert self._conn is not None
            conditions: list[str] = []
            params: list[object] = []
            if class_name:
                conditions.append("class_name = ?")
                params.append(class_name)
            if camera_id:
                conditions.append("camera_id = ?")
                params.append(camera_id)
            if kind:
                conditions.append("kind = ?")
                params.append(kind)
            where = (
                "WHERE " + " AND ".join(conditions) if conditions else ""
            )
            return list(
                self._conn.execute(
                    f"SELECT * FROM detections {where} "
                    "ORDER BY created_at, detection_id",
                    params,
                ).fetchall()
            )

    def set_source(self, recording_id: str, source: str) -> bool:
        """Set a recording's origin (``camera_N`` or ``upload``).

        Args:
            recording_id: Full or prefix id.
            source: Origin label.

        Returns:
            bool: Whether a row was updated.
        """
        with self._lock:
            self._require_open()
            assert self._conn is not None
            record = self.get_recording(recording_id)
            if record is None:
                return False
            with self._conn:
                self._conn.execute(
                    "UPDATE recordings SET source = ? "
                    "WHERE recording_id = ?",
                    (source, record.recording_id),
                )
            return True

    # -- Internals -----------------------------------------------------------------

    def _require_open(self) -> None:
        """Raise when the connection has not been initialized."""
        if self._conn is None:
            raise StorageError(
                "Database not initialized; call initialize() first"
            )

    def _tags_for(self, recording_id: str) -> tuple[str, ...]:
        """Return tag names for one recording_id (already open)."""
        assert self._conn is not None
        rows = self._conn.execute(
            """
            SELECT t.name FROM tags t
            JOIN recording_tags rt ON rt.tag_id = t.tag_id
            WHERE rt.recording_id = ? ORDER BY t.name
            """,
            (recording_id,),
        ).fetchall()
        return tuple(str(r[0]) for r in rows)

    @staticmethod
    def _row_to_record(
        row: sqlite3.Row, tags: tuple[str, ...]
    ) -> IndexedRecording:
        """Convert a recordings row + tags to the model.

        Args:
            row: SQLite row.
            tags: Tag names for the recording.

        Returns:
            IndexedRecording: The model.
        """
        return IndexedRecording(
            recording_id=str(row["recording_id"]),
            filename=str(row["filename"]),
            storage_path=str(row["storage_path"]),
            timestamp=str(row["timestamp"]),
            duration_seconds=float(row["duration_seconds"]),
            camera_id=str(row["camera_id"]),
            file_size=int(row["file_size"]),
            encryption_algorithm=str(row["encryption_algorithm"]),
            encryption_version=int(row["encryption_version"]),
            verification_status=str(row["verification_status"]),
            description=str(row["description"]),
            event_type=str(row["event_type"]),
            created_at=str(row["created_at"]),
            tags=tags,
        )

    @property
    def connection(self) -> sqlite3.Connection:
        """Return the live connection (internal; for search queries)."""
        self._require_open()
        assert self._conn is not None
        return self._conn

    @property
    def lock(self) -> threading.RLock:
        """Return the internal lock (search module synchronizes on it)."""
        return self._lock


def _normalize_tag(name: str) -> str:
    """Normalize a tag name: strip whitespace, lowercase.

    Args:
        name: Raw tag name.

    Returns:
        str: Normalized tag name.

    Raises:
        ValueError: If the normalized name is empty.
    """
    normalized = name.strip().lower()
    if not normalized:
        raise ValueError("Tag name must not be empty")
    return normalized
