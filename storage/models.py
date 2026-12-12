"""Row models returned by the storage layer."""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = [
    "IndexedRecording",
    "PlaybackStatus",
    "RecoveryReport",
    "SearchFilters",
    "SearchResult",
    "SortOrder",
]


@dataclass(frozen=True, slots=True)
class IndexedRecording:
    """One row of the ``recordings`` table plus its tags.

    Attributes:
        recording_id: Vault recording identifier (UUID hex).
        filename: Encrypted filename (basename).
        storage_path: Path relative to the vault root when possible.
        timestamp: Recording creation timestamp (ISO-8601).
        duration_seconds: Clip duration.
        camera_id: Originating camera identifier (``camera_0``...).
        file_size: Encrypted file size in bytes.
        encryption_algorithm: e.g. ``"AES-256-GCM"``.
        encryption_version: Vault chunk-format version.
        verification_status: ``"verified"`` once the encrypted file
            was authenticated at finalize time.
        description: Optional free-text description.
        event_type: Optional classification (reserved for future CV).
        created_at: Index insertion timestamp.
        tags: Tag names attached to this recording.
    """

    recording_id: str
    filename: str
    storage_path: str
    timestamp: str
    duration_seconds: float
    camera_id: str
    file_size: int
    encryption_algorithm: str = "AES-256-GCM"
    encryption_version: int = 1
    verification_status: str = "verified"
    description: str = ""
    event_type: str = ""
    created_at: str = ""
    tags: tuple[str, ...] = ()

    @property
    def is_verified(self) -> bool:
        """Return True when the recording passed authentication."""
        return self.verification_status == "verified"


@dataclass(frozen=True, slots=True)
class SearchFilters:
    """Combined, metadata-only search filters (all optional).

    Attributes:
        recording_id_contains: Substring match on recording id.
        date_from: Inclusive ISO date/datetime lower bound.
        date_to: Inclusive ISO date/datetime upper bound.
        camera_id: Exact camera identifier.
        event_type: Exact event classification.
        tags: Recording must carry ALL of these tags.
        min_duration: Minimum duration seconds.
        max_duration: Maximum duration seconds.
        min_file_size: Minimum encrypted size bytes.
        max_file_size: Maximum encrypted size bytes.
    """

    recording_id_contains: str = ""
    date_from: str = ""
    date_to: str = ""
    camera_id: str = ""
    event_type: str = ""
    tags: tuple[str, ...] = ()
    min_duration: float | None = None
    max_duration: float | None = None
    min_file_size: int | None = None
    max_file_size: int | None = None


@dataclass(frozen=True, slots=True)
class SortOrder:
    """Result ordering for searches."""

    NEWEST_FIRST = "timestamp DESC, created_at DESC"
    OLDEST_FIRST = "timestamp ASC, created_at ASC"
    SHORTEST_FIRST = "duration_seconds ASC"
    LONGEST_FIRST = "duration_seconds DESC"
    SMALLEST_FIRST = "file_size ASC"
    LARGEST_FIRST = "file_size DESC"


@dataclass(frozen=True, slots=True)
class SearchResult:
    """One page of search results.

    Attributes:
        items: Recordings on this page.
        total: Total matches across all pages.
        page: 1-based page number.
        page_size: Items per page.
    """

    items: tuple[IndexedRecording, ...]
    total: int
    page: int
    page_size: int

    @property
    def total_pages(self) -> int:
        """Return the number of pages (at least 1)."""
        if self.page_size <= 0:
            return 1
        return max(1, -(-self.total // self.page_size))


@dataclass(frozen=True, slots=True)
class PlaybackStatus:
    """Snapshot of playback state.

    Attributes:
        is_playing: Whether a playback session is active.
        recording_id: Recording being played, when active.
        frames_shown: Frames decoded/displayed so far.
        authenticated_chunks: Chunks verified so far.
        message: Last status/error message.
    """

    is_playing: bool = False
    recording_id: str = ""
    frames_shown: int = 0
    authenticated_chunks: int = 0
    message: str = ""


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    """Outcome of a vault/index reconciliation scan.

    Attributes:
        orphaned_files: ``.enc`` files with no database row.
        missing_files: Database rows whose ``.enc`` file is gone.
        invalid_metadata: Metadata sidecars that failed to parse.
    """

    orphaned_files: tuple[str, ...] = field(default_factory=tuple)
    missing_files: tuple[str, ...] = field(default_factory=tuple)
    invalid_metadata: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_clean(self) -> bool:
        """Return True when vault and index agree completely."""
        return not (
            self.orphaned_files or self.missing_files or self.invalid_metadata
        )
