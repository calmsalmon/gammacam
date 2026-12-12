"""SQLite indexing, tagging, search, and direct playback for vaults.

Importing this package touches no hardware and opens no vault.  The
encryption format and key hierarchy stay in :mod:`security` —
this layer consumes finalized recordings only.

Public interface:
    DatabaseManager, RecordingIndexer, TagManager,
    RecordingSearch, PlaybackManager, and the storage models.
"""

from __future__ import annotations

from storage.database_manager import DatabaseManager
from storage.exceptions import (
    DuplicateRecordingError,
    PlaybackError,
    RecordingNotFoundError,
    StorageError,
    TagNotFoundError,
)
from storage.models import (
    IndexedRecording,
    PlaybackStatus,
    RecoveryReport,
    SearchFilters,
    SearchResult,
    SortOrder,
)
from storage.playback_manager import PlaybackManager
from storage.recording_indexer import RecordingIndexer, automatic_tags
from storage.recording_search import RecordingSearch
from storage.tag_manager import TagManager

__all__ = [
    "DatabaseManager",
    "DuplicateRecordingError",
    "IndexedRecording",
    "PlaybackError",
    "PlaybackManager",
    "PlaybackStatus",
    "RecordingIndexer",
    "RecordingNotFoundError",
    "RecordingSearch",
    "RecoveryReport",
    "SearchFilters",
    "SearchResult",
    "SortOrder",
    "StorageError",
    "TagManager",
    "TagNotFoundError",
    "automatic_tags",
]
