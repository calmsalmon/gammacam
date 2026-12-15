"""Unified security-system facade over vault, index, cameras, detection.

One object wires the subsystems together: encrypted vault (with
SQLite indexing hook), multi-camera registry/stream manager,
ingestion, detection analysis, search, playback, and export.  All
operations delegate to the existing subsystem APIs — no logic is
reimplemented here.
"""

from __future__ import annotations

import logging
from pathlib import Path

from multicam.registry import CameraRegistry
from multicam.stream_manager import StreamManager
from multicam.transport import SimulatedTransport, UsbTransport
from security.vault_manager import VaultManager
from security.video_export import ExportResult, export_recording
from storage.database_manager import DatabaseManager
from storage.models import SearchFilters, SearchResult
from storage.playback_manager import PlaybackManager
from storage.recording_indexer import RecordingIndexer
from storage.recording_search import RecordingSearch
from unified.detection_adapter import DetectionAdapter
from unified.ingestion import IngestionPipeline
from unified.models import (
    AnalysisReport,
    IngestResult,
    SystemHealth,
)

__all__ = ["SecuritySystem"]

logger = logging.getLogger(__name__)


class SecuritySystem:
    """One facade for the whole platform.

    Args:
        vault_dir: Vault root (created on first use via vault API).
        password: Master password (kept only in memory here).
        detector: Optional injected detector for analysis/tests.
        model_path: YOLO weights path for default detection.
    """

    def __init__(
        self,
        vault_dir: Path,
        password: str,
        detector: object | None = None,
        model_path: Path | None = None,
    ) -> None:
        self._vault_dir = Path(vault_dir)
        self._password = password
        self._detector = detector
        self._model_path = model_path

        self._db = DatabaseManager(
            self._vault_dir / "database" / "recordings.db"
        )
        self._db.initialize()
        self._indexer = RecordingIndexer(self._db, self._vault_dir)
        self._vault = VaultManager(self._vault_dir, indexer=self._indexer)
        if self._vault.is_created:
            self._vault.open_with_password(password)
        self._registry = CameraRegistry(self._vault_dir / "cameras.json")
        self._search = RecordingSearch(self._db)
        self._ingestion = IngestionPipeline(self._vault, self._db)
        self._adapter = DetectionAdapter(
            self._vault, self._db,
            detector=detector, model_path=model_path,
        )

    # -- Accessors -------------------------------------------------------------------

    @property
    def vault(self) -> VaultManager:
        """Return the vault manager."""
        return self._vault

    @property
    def database(self) -> DatabaseManager:
        """Return the index database manager."""
        return self._db

    @property
    def registry(self) -> CameraRegistry:
        """Return the camera registry."""
        return self._registry

    @property
    def is_unlocked(self) -> bool:
        """Return True when the vault is unlocked."""
        return self._vault.is_unlocked

    def lock(self) -> None:
        """Lock the vault and close the database."""
        self._vault.lock()
        self._db.close()

    # -- Creation ------------------------------------------------------------------

    def create_vault(self) -> bool:
        """Create the vault with the constructor password.

        Returns:
            bool: True when created (False if it already existed).
        """
        if self._vault.is_created:
            return False
        self._vault.create(self._password)
        return True

    # -- Ingestion (user video) -------------------------------------------------------

    def ingest_upload(self, path: Path) -> IngestResult:
        """Validate → encrypt → index one user-supplied video.

        Args:
            path: Video file to ingest.

        Returns:
            IngestResult: Vault identity on success.
        """
        return self._ingestion.ingest(Path(path))

    # -- Cameras -----------------------------------------------------------------------

    def make_stream_manager(self, transport_kind: str = "simulated") -> StreamManager:
        """Build a stream manager wired to this vault/index.

        Args:
            transport_kind: ``simulated`` or ``usb``.

        Returns:
            StreamManager: Ready manager (detector sink attached so
                live blocks are attributed; full CV analysis of live
                sessions runs via :meth:`analyze` on recordings).
        """
        transport: object = (
            UsbTransport()
            if transport_kind == "usb"
            else SimulatedTransport()
        )

        def vault_factory(camera_id: str) -> VaultManager:
            vault = VaultManager(self._vault_dir, indexer=self._indexer)
            vault.open_with_password(self._password)
            return vault

        manager = StreamManager(
            self._registry, vault_factory, transport
        )
        manager.set_detection_sink(self._adapter.make_live_sink())
        return manager

    # -- Search / retrieval -------------------------------------------------------------

    def search(
        self,
        filters: SearchFilters | None = None,
        sort: str = "newest",
        page: int = 1,
        page_size: int = 50,
    ) -> SearchResult:
        """Search recordings across all cameras/uploads (metadata only).

        Args:
            filters: Optional combined filters.
            sort: Sort key.
            page: 1-based page.
            page_size: Page size.
        """
        return self._search.search(
            filters, sort=sort, page=page, page_size=page_size
        )

    def search_detections(
        self, class_name: str = "", camera_id: str = "", kind: str = ""
    ) -> list[object]:
        """Search stored detections/events by class/camera/kind.

        Args:
            class_name: Detected class or event type.
            camera_id: Camera filter.
            kind: ``detection`` or ``event``.
        """
        return self._db.search_detections(class_name, camera_id, kind)

    # -- Export / playback ----------------------------------------------------------------

    def export(
        self, recording_id: str, destination: Path, overwrite: bool = False
    ) -> ExportResult:
        """Export one recording (any camera/upload) to a playable file.

        Args:
            recording_id: Full or prefix id.
            destination: Output path.
            overwrite: Allow replacing existing file.
        """
        return export_recording(
            self._vault, recording_id, Path(destination), overwrite=overwrite
        )

    def play(self, recording_id: str, frame_sink: object | None = None) -> object:
        """Play one encrypted recording in memory (no plaintext file).

        Args:
            recording_id: Full or prefix id.
            frame_sink: Optional callable(frame); window when None.

        Returns:
            PlaybackStatus: Final status after wait().
        """
        from storage.playback_manager import PlaybackManager

        player = PlaybackManager(
            self._vault, self._db,
            frame_sink=frame_sink,  # type: ignore[arg-type]
        )
        player.play(recording_id)
        return player.wait(timeout=120.0)

    # -- Detection --------------------------------------------------------------------------

    def analyze(self, recording_id: str) -> AnalysisReport:
        """Run detection/tracking/events over a stored recording.

        Args:
            recording_id: Full or prefix id.

        Returns:
            AnalysisReport: Stored detection/event counts.
        """
        return self._adapter.analyze_recording(recording_id)

    # -- Health --------------------------------------------------------------------------------

    def health(self) -> SystemHealth:
        """Snapshot subsystem health.

        Returns:
            SystemHealth: Vault/index/camera/encoder/model status.
        """
        from camera.streaming_recorder import find_ffmpeg

        notes: list[str] = []
        models_available = (
            self._model_path or Path("models/yolo26n.pt")
        ).exists()
        if not models_available:
            notes.append(
                "YOLO weights not found (models/yolo26n.pt); detection "
                "analysis unavailable until placed during setup"
            )
        streaming = 0
        return SystemHealth(
            vault_unlocked=self._vault.is_unlocked,
            recordings_indexed=len(self._db.all_recording_ids()),
            detections_stored=len(self._db.search_detections()),
            cameras_registered=len(self._registry),
            cameras_streaming=streaming,
            ffmpeg_available=find_ffmpeg() is not None,
            models_available=models_available,
            notes=tuple(notes),
        )
