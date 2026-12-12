"""Manual tagging facade over the SQLite index.

Tag operations touch metadata only — they never decrypt recordings.
"""

from __future__ import annotations

from storage.database_manager import DatabaseManager
from storage.models import IndexedRecording

__all__ = ["TagManager"]


class TagManager:
    """Add/remove/rename tags and query recordings by tag.

    Args:
        db: Initialized database manager.
    """

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def add_tag(self, recording_id: str, tag: str) -> None:
        """Attach a tag to a recording (idempotent).

        Args:
            recording_id: Full or prefix id.
            tag: Tag name.
        """
        self._db.attach_tag(recording_id, tag)

    def add_tags(self, recording_id: str, tags: list[str]) -> None:
        """Attach several tags to a recording.

        Args:
            recording_id: Full or prefix id.
            tags: Tag names.
        """
        for tag in tags:
            self._db.attach_tag(recording_id, tag)

    def remove_tag(self, recording_id: str, tag: str) -> bool:
        """Detach a tag from a recording.

        Args:
            recording_id: Full or prefix id.
            tag: Tag name.

        Returns:
            bool: Whether a link was removed.
        """
        return self._db.detach_tag(recording_id, tag)

    def rename_tag(self, old_name: str, new_name: str) -> None:
        """Rename a tag across all recordings.

        Args:
            old_name: Existing tag name.
            new_name: Replacement name.
        """
        self._db.rename_tag(old_name, new_name)

    def delete_tag(self, name: str) -> bool:
        """Delete a tag and all its links.

        Args:
            name: Tag name.

        Returns:
            bool: Whether the tag existed.
        """
        return self._db.delete_tag(name)

    def list_tags(self) -> list[str]:
        """Return all tag names, alphabetically."""
        return self._db.list_tags()

    def recordings_for_tag(self, tag: str) -> list[IndexedRecording]:
        """Return recordings carrying a tag, newest first.

        Args:
            tag: Tag name.

        Returns:
            list[IndexedRecording]: Matching recordings.
        """
        return self._db.recordings_for_tag(tag)

    def tags_for(self, recording_id: str) -> tuple[str, ...]:
        """Return the tags attached to one recording.

        Args:
            recording_id: Full or prefix id.

        Returns:
            tuple[str, ...]: Tag names (empty when not indexed).
        """
        record = self._db.get_recording(recording_id)
        return record.tags if record is not None else ()
