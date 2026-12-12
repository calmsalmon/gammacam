"""Automatic indexing of finalized vault recordings.

The indexer converts a vault :class:`RecordingMetadata` into an
SQLite row after the encrypted file has been finalized, then applies
*truthful* automatic tags derived only from recorded metadata
(camera source, time of day, calendar date).  No object/event tags
(person/vehicle/motion) are ever guessed here — those belong to a
future CV module, which may call :meth:`RecordingIndexer.set_event_type`
or the tag manager when real detection exists.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from security.models import RecordingMetadata
from storage.database_manager import DatabaseManager
from storage.models import IndexedRecording

__all__ = ["RecordingIndexer", "automatic_tags"]

logger = logging.getLogger(__name__)


def automatic_tags(metadata: RecordingMetadata) -> list[str]:
    """Derive truthful automatic tags from recording metadata.

    Tags generated: ``camera_<index>``, ``recording_source``,
    time-of-day bucket (``morning|afternoon|evening|night``), and
    ``date_YYYY-MM-DD``.  Nothing about detected objects/events is
    inferred.

    Args:
        metadata: Finalized recording metadata.

    Returns:
        list[str]: Tag names (normalized lowercase).
    """
    if metadata.camera_index < 0:
        tags = ["upload", "recording_source"]
    else:
        tags = [f"camera_{metadata.camera_index}", "recording_source"]
    try:
        moment = datetime.fromisoformat(metadata.created_at)
    except ValueError:
        return tags
    hour = moment.hour
    if 5 <= hour < 12:
        tags.append("morning")
    elif 12 <= hour < 17:
        tags.append("afternoon")
    elif 17 <= hour < 22:
        tags.append("evening")
    else:
        tags.append("night")
    tags.append(f"date_{moment.date().isoformat()}")
    return tags


class RecordingIndexer:
    """Inserts finalized recordings into the SQLite index.

    Args:
        db: Initialized database manager.
        vault_dir: Vault root (for relative storage paths).
    """

    def __init__(self, db: DatabaseManager, vault_dir: Path) -> None:
        self._db = db
        self._vault_dir = Path(vault_dir)

    @property
    def database(self) -> DatabaseManager:
        """Return the underlying database manager."""
        return self._db

    def index_recording(
        self,
        metadata: RecordingMetadata,
        apply_auto_tags: bool = True,
    ) -> IndexedRecording:
        """Insert one finalized recording into the index.

        Must only be called after the ``.enc`` file is finalized
        (temp-file → atomic rename completed by the vault).

        Args:
            metadata: Vault metadata for the recording.
            apply_auto_tags: Attach derived automatic tags.

        Returns:
            IndexedRecording: The indexed row (with tags).

        Raises:
            DuplicateRecordingError: If already indexed.
        """
        enc_path = (
            self._vault_dir
            / "recordings"
            / f"recording_{metadata.recording_id[:12]}.enc"
        )
        try:
            relative = enc_path.relative_to(self._vault_dir).as_posix()
        except ValueError:
            relative = enc_path.as_posix()
        # camera_index < 0 marks a user upload (no camera identity).
        is_upload = metadata.camera_index < 0
        record = IndexedRecording(
            recording_id=metadata.recording_id,
            filename=enc_path.name,
            storage_path=relative,
            timestamp=metadata.created_at,
            duration_seconds=metadata.duration_seconds,
            camera_id="" if is_upload else f"camera_{metadata.camera_index}",
            file_size=metadata.ciphertext_size,
            encryption_algorithm="AES-256-GCM",
            encryption_version=1,
            verification_status="verified",
            created_at=datetime.now().astimezone().isoformat(),
        )
        self._db.insert_recording(record)
        if apply_auto_tags:
            for tag in automatic_tags(metadata):
                self._db.attach_tag(metadata.recording_id, tag)
        logger.info(
            "Indexed recording %s (%s, %d bytes)",
            metadata.recording_id[:12], record.camera_id, record.file_size,
        )
        indexed = self._db.get_recording(metadata.recording_id)
        assert indexed is not None
        return indexed

    def recover(self) -> RecoveryReport:
        """Reconcile the vault directory with the index (read-mostly).

        - ``.enc`` files whose metadata sidecar exists and parses are
          indexed (orphans repaired).
        - Sidecars that fail to parse are reported, never guessed.
        - Database rows whose file vanished are reported (the row is
          kept; deletion is an owner decision).

        Returns:
            RecoveryReport: Orphans found, missing files, bad metadata.
        """
        import json

        from storage.models import RecoveryReport as _Report

        recordings_dir = self._vault_dir / "recordings"
        metadata_dir = self._vault_dir / "metadata"
        indexed_ids = set(self._db.all_recording_ids())
        orphaned: list[str] = []
        invalid: list[str] = []
        seen_ids: set[str] = set()
        if recordings_dir.is_dir():
            for enc_path in sorted(recordings_dir.glob("*.enc")):
                short = enc_path.stem.removeprefix("recording_")
                match = next(
                    (i for i in indexed_ids if i.startswith(short)), None
                )
                if match is not None:
                    seen_ids.add(match)
                    continue
                # Orphan (not in index): index only with a valid
                # metadata sidecar; record it either way.
                orphaned.append(enc_path.name)
                sidecar = metadata_dir / f"{short}.json"
                if not sidecar.exists():
                    invalid.append(enc_path.name)
                    continue
                try:
                    data = json.loads(sidecar.read_text(encoding="utf-8"))
                    metadata = RecordingMetadata.from_dict(data)
                except (ValueError, OSError):
                    invalid.append(enc_path.name)
                    continue
                try:
                    self.index_recording(metadata)
                    seen_ids.add(metadata.recording_id)
                except Exception:  # noqa: BLE001 - report, keep scanning
                    logger.exception(
                        "Recovery re-index failed for %s", enc_path.name
                    )
                    invalid.append(enc_path.name)
        missing = tuple(
            rid for rid in sorted(indexed_ids - seen_ids)
            if not (
                self._vault_dir / "recordings"
                / f"recording_{rid[:12]}.enc"
            ).exists()
        )
        return _Report(
            orphaned_files=tuple(orphaned),
            missing_files=missing,
            invalid_metadata=tuple(invalid),
        )

    def set_event_type(self, recording_id: str, event_type: str) -> bool:
        """Set the CV-owned event classification for a recording.

        Args:
            recording_id: Full or prefix id.
            event_type: Classification from a real detection module.

        Returns:
            bool: Whether a row was updated.
        """
        return self._db.set_event_type(recording_id, event_type)

    def set_description(self, recording_id: str, description: str) -> bool:
        """Set a recording's free-text description.

        Args:
            recording_id: Full or prefix id.
            description: New description.

        Returns:
            bool: Whether a row was updated.
        """
        return self._db.set_description(recording_id, description)
