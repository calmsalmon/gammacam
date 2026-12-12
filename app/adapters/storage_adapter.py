"""Adapters over the existing encrypted vault and SQLite index.

No competing encryption system is introduced here: recordings are
stored and retrieved exclusively through ``security.VaultManager``
(AES-256-GCM chunks, existing key management), indexed through the
existing ``storage`` package, and exported through the existing
validated ``security.video_export.export_recording``.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path

from app.models import DetectionRecord

logger = logging.getLogger(__name__)

__all__ = ["EncryptedStorageAdapter", "RecordingServiceError", "VaultNotConfiguredError"]


class VaultNotConfiguredError(RuntimeError):
    """No vault exists yet; the user must create/unlock one locally."""


class RecordingServiceError(RuntimeError):
    """An encrypted-storage operation failed (message is user-facing)."""


class EncryptedStorageAdapter:
    """Facade over VaultManager + RecordingIndexer + RecordingSearch.

    Args:
        vault_dir: Existing vault root (created by ``create_vault``).
    """

    def __init__(self, vault_dir: Path) -> None:
        self._vault_dir = Path(vault_dir)
        self._vault: object | None = None
        self._db: object | None = None
        self._indexer: object | None = None
        self._search: object | None = None
        self._lock = threading.RLock()
        self._last_recording_at = ""
        self._last_recording_error = ""
        self._detections: list[DetectionRecord] = []
        self._detection_errors: list[str] = []

    # -- Vault lifecycle ---------------------------------------------------------

    @property
    def vault_exists(self) -> bool:
        """Return True when a vault has been created in vault_dir."""
        from security.vault_manager import VaultManager

        return VaultManager(self._vault_dir).is_created

    @property
    def is_unlocked(self) -> bool:
        """Return True while the vault master key is in memory."""
        with self._lock:
            return self._vault is not None and bool(
                getattr(self._vault, "is_unlocked", False)
            )

    def create_vault(self, password: str, enable_recovery: bool = False) -> dict[str, object]:
        """Create a new local vault and unlock it.

        Args:
            password: Master password (>= 12 chars, enforced by the
                existing password policy).
            enable_recovery: Also wrap the key under a one-time
                recovery key returned to the caller exactly once.

        Returns:
            dict[str, object]: ``{created, recovery_key_hex?}`` —
            the recovery key is never stored by this adapter.
        """
        from security.vault_manager import VaultManager

        vault = self._new_vault()
        try:
            _config, recovery_key = vault.create(
                password, enable_recovery=enable_recovery
            )
        except Exception as err:
            raise RecordingServiceError(str(err)) from err
        self._attach(vault)
        result: dict[str, object] = {"created": True}
        if recovery_key is not None:
            result["recovery_key_hex"] = bytes(recovery_key).hex()
        return result

    def unlock(self, password: str) -> None:
        """Unlock an existing vault with its master password."""
        from security.vault_manager import VaultManager

        if not VaultManager(self._vault_dir).is_created:
            raise VaultNotConfiguredError(
                "No encrypted vault exists yet. Create one first; "
                "recordings cannot be stored without it."
            )
        vault = self._new_vault()
        try:
            vault.open_with_password(password)
        except Exception as err:
            raise RecordingServiceError(f"Vault unlock failed: {err}") from err
        self._attach(vault)

    def lock(self) -> None:
        """Lock the vault and forget the master key."""
        with self._lock:
            if self._vault is not None:
                self._vault.lock()  # type: ignore[attr-defined]

    def status(self) -> dict[str, object]:
        """Return vault/encryption/index status for the health panel."""
        exists = self.vault_exists
        unlocked = self.is_unlocked
        free_bytes = self._free_bytes()
        return {
            "vault_exists": exists,
            "vault_unlocked": unlocked,
            "encryption": "AES-256-GCM (existing vault)" if unlocked else "unavailable (vault locked)",
            "index_database": "available" if self._db is not None else "unavailable",
            "storage_free_bytes": free_bytes,
            "storage": "available" if free_bytes > 0 else "unavailable",
            "last_successful_recording_at": self._last_recording_at,
            "last_recording_error": self._last_recording_error,
        }

    def _free_bytes(self) -> int:
        """Return free bytes on the vault volume (0 if unknown)."""
        try:
            self._vault_dir.mkdir(parents=True, exist_ok=True)
            return int(shutil.disk_usage(self._vault_dir).free)
        except OSError:
            return 0

    def _new_vault(self) -> object:
        """Build a VaultManager with the SQLite indexer attached."""
        from security.vault_manager import VaultManager
        from storage.database_manager import DatabaseManager
        from storage.recording_indexer import RecordingIndexer

        db_path = self._vault_dir / "database" / "recordings.db"
        db = DatabaseManager(db_path)
        db.initialize()
        indexer = RecordingIndexer(db, self._vault_dir)
        return VaultManager(self._vault_dir, indexer=indexer)

    def _attach(self, vault: object) -> None:
        """Remember an unlocked vault and its index objects."""
        with self._lock:
            self._vault = vault
            indexer = getattr(vault, "_indexer", None)
            self._indexer = indexer
            self._db = getattr(indexer, "database", None) if indexer else None
            if self._db is not None:
                from storage.recording_search import RecordingSearch

                self._search = RecordingSearch(self._db)
            else:
                self._search = None

    def _require_vault(self) -> object:
        """Return the unlocked vault or raise a clear error."""
        with self._lock:
            if self._vault is None or not self.is_unlocked:
                raise RecordingServiceError(
                    "Encrypted vault is locked. Unlock it locally "
                    "before recording or accessing recordings."
                )
            return self._vault

    # -- Recording -----------------------------------------------------------------

    def store_stream(
        self,
        chunks: object,
        *,
        width: int = 0,
        height: int = 0,
        camera_index: int = 0,
        codec: str = "libx264",
        container: str = "matroska",
    ) -> str:
        """Encrypt one encoded stream via the existing vault.

        This is the ``store`` callback contract used by
        ``camera.StreamingRecorder``.

        Returns:
            str: Recording id (hex).
        """
        vault = self._require_vault()
        metadata = vault.store_stream(  # type: ignore[attr-defined]
            chunks,
            width=width,
            height=height,
            camera_index=camera_index,
            codec=codec,
            container=container,
        )
        self._last_recording_at = str(metadata.created_at)
        self._last_recording_error = ""
        return str(metadata.recording_id)

    def note_recording_failure(self, message: str) -> None:
        """Record the latest recording failure for the health panel."""
        self._last_recording_error = message
        logger.warning("Recording failed: %s", message)

    def note_recording_success(self, when_iso: str) -> None:
        """Record the latest successful recording time."""
        self._last_recording_at = when_iso

    # -- Listing / search ----------------------------------------------------------

    def list_recordings(self) -> list[dict[str, object]]:
        """List vault recordings (metadata only; decrypts nothing)."""
        vault = self._require_vault()
        try:
            records = vault.list_recordings()  # type: ignore[attr-defined]
        except Exception as err:
            raise RecordingServiceError(str(err)) from err
        return [_metadata_dict(record) for record in records]

    def search_recordings(
        self, query: str = "", camera_id: str = "", page: int = 1, page_size: int = 50
    ) -> dict[str, object]:
        """Search the local SQLite index (works fully offline)."""
        with self._lock:
            search = self._search
        if search is None:
            # Fall back to vault sidecars if the index is not attached
            # yet (e.g. vault unlocked in a previous process).
            return {
                "items": self._filter_sidecars(query, camera_id),
                "total": 0,
                "page": page,
                "page_size": page_size,
                "source": "vault_metadata",
            }
        from storage.models import SearchFilters

        filters = SearchFilters(
            recording_id_contains=query.strip(),
            camera_id=camera_id.strip(),
        )
        try:
            result = search.search(filters=filters, page=page, page_size=page_size)
        except ValueError as err:
            raise RecordingServiceError(str(err)) from err
        return {
            "items": [asdict(item) for item in result.items],
            "total": result.total,
            "page": result.page,
            "page_size": result.page_size,
            "source": "sqlite_index",
        }

    def _filter_sidecars(self, query: str, camera_id: str) -> list[dict[str, object]]:
        """Filter vault metadata in memory (no index attached)."""
        items = self.list_recordings()
        if query:
            needle = query.lower()
            items = [i for i in items if needle in str(i.get("recording_id", "")).lower()]
        if camera_id:
            items = [i for i in items if str(i.get("camera_id", "")) == camera_id]
        return items

    # -- Playback / download (validated export) --------------------------------------

    def export_recording_file(
        self, recording_id: str, destination_dir: Path
    ) -> Path:
        """Decrypt one recording to a validated playable file.

        Uses the existing ``export_recording`` (temp file, integrity
        and decodability validation, atomic rename). The original
        ``.enc`` file is never modified.

        Args:
            recording_id: Full or 12-char recording id.
            destination_dir: Directory for the exported file.

        Returns:
            Path: The exported playable video file.

        Raises:
            RecordingServiceError: On lock/validation failures.
        """
        vault = self._require_vault()
        from security.video_export import export_recording

        destination_dir.mkdir(parents=True, exist_ok=True)
        staging = destination_dir / f".export-{recording_id[:12]}.tmp"
        try:
            result = export_recording(vault, recording_id, staging, overwrite=True)
        except Exception as err:
            raise RecordingServiceError(str(err)) from err
        if not result.is_success or result.destination is None:
            raise RecordingServiceError(result.error or "Export failed validation")
        suffix = Path(result.destination).suffix or ".mkv"
        final = destination_dir / f"recording_{recording_id[:12]}{suffix}"
        # export_recording already validated + atomically placed the
        # file at `staging`; give it its playable name.
        shutil.move(str(result.destination), str(final))
        return final

    def decrypt_to_temp(self, recording_id: str) -> Path:
        """Decrypt a recording into a temp file for HTTP streaming.

        Playback streams from this file and deletes it afterwards;
        the encrypted original is untouched. (Live preview never
        touches this path.)
        """
        vault = self._require_vault()
        from security.recording_retriever import RecordingRetriever

        retriever = RecordingRetriever(vault)  # type: ignore[arg-type]
        tmp_dir = Path(tempfile.mkdtemp(prefix="neodev-playback-"))
        try:
            destination = retriever.decrypt_recording(
                recording_id, tmp_dir / "clip.mkv", export_root=tmp_dir
            )
        except Exception as err:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise RecordingServiceError(str(err)) from err
        return destination

    # -- Detection records (populated only by a real local detector) -----------------

    def record_detection(self, record: DetectionRecord) -> None:
        """Store one real detection event for the events panel."""
        with self._lock:
            self._detections.append(record)
            self._detections = self._detections[-500:]

    def record_detection_error(self, message: str) -> None:
        """Store one detection-pipeline error for display."""
        with self._lock:
            self._detection_errors.append(message)
            self._detection_errors = self._detection_errors[-50:]

    def detections(self) -> list[dict[str, object]]:
        """Return recent detection records (newest first)."""
        with self._lock:
            return [asdict(d) for d in reversed(self._detections)]

    def detection_errors(self) -> list[str]:
        """Return recent detection error messages."""
        with self._lock:
            return list(self._detection_errors)


def _metadata_dict(metadata: object) -> dict[str, object]:
    """Convert vault RecordingMetadata to a JSON-ready dict."""
    return {
        "recording_id": str(getattr(metadata, "recording_id", "")),
        "created_at": str(getattr(metadata, "created_at", "")),
        "timestamp": str(getattr(metadata, "created_at", "")),
        "duration_seconds": float(getattr(metadata, "duration_seconds", 0.0)),
        "width": int(getattr(metadata, "width", 0)),
        "height": int(getattr(metadata, "height", 0)),
        "fps": float(getattr(metadata, "fps", 0.0)),
        "frame_count": int(getattr(metadata, "frame_count", 0)),
        "camera_index": int(getattr(metadata, "camera_index", 0)),
        "camera_id": f"camera_{int(getattr(metadata, 'camera_index', 0))}",
        "codec": str(getattr(metadata, "codec", "")),
        "plaintext_size": int(getattr(metadata, "plaintext_size", 0)),
        "file_size": int(getattr(metadata, "ciphertext_size", 0)),
        "encryption_algorithm": "AES-256-GCM",
    }
