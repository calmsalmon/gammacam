"""User-video ingestion: validate → probe → encrypt → index.

Uploaded files enter through the *same* vault streaming encryption
and SQLite indexing as camera recordings, tagged ``source=upload``
with ``camera_id`` left empty.  The source file is read in bounded
chunks; nothing is loaded whole into memory, and the user's
original file is never modified or deleted.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

from unified.exceptions import IngestionError
from unified.models import IngestResult, ProbeInfo

__all__ = ["IngestionPipeline", "probe_video"]

logger = logging.getLogger(__name__)

_READ_CHUNK = 1024 * 1024
_VIDEO_SUFFIXES = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v"}


def probe_video(path: Path) -> ProbeInfo:
    """Probe a video file's properties with OpenCV (headers only).

    Args:
        path: Video file to probe.

    Returns:
        ProbeInfo: Width/height/fps/frames/duration/size.

    Raises:
        IngestionError: If the file is missing, empty, has an
            unsupported extension, or cannot be opened/decoded.
    """
    path = Path(path)
    if not path.exists():
        raise IngestionError(f"Video file not found: {path}")
    if path.suffix.lower() not in _VIDEO_SUFFIXES:
        raise IngestionError(
            f"Unsupported video extension {path.suffix!r}; "
            f"supported: {', '.join(sorted(_VIDEO_SUFFIXES))}"
        )
    size = path.stat().st_size
    if size == 0:
        raise IngestionError(f"Video file is empty: {path}")
    try:
        import cv2
    except ImportError as err:
        raise IngestionError(
            "OpenCV is not installed; run: pip install -r requirements.txt"
        ) from err
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise IngestionError(f"Cannot open video file: {path}")
        ok, _frame = capture.read()
        if not ok:
            raise IngestionError(
                f"Video file yields no decodable frame: {path}"
            )
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
        frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    finally:
        capture.release()
    duration = frames / fps if fps > 0 and frames > 0 else 0.0
    return ProbeInfo(
        path=path,
        width=width,
        height=height,
        fps=fps,
        frame_count=frames,
        duration_seconds=duration,
        codec=path.suffix.lower().lstrip("."),
        size_bytes=size,
    )


class IngestionPipeline:
    """Encrypts + indexes user-supplied videos into the vault.

    Args:
        vault: Unlocked vault manager (indexer attached by caller).
        database: Index database (for source tagging).
    """

    def __init__(self, vault: object, database: object) -> None:
        self._vault = vault
        self._db = database

    def ingest(self, path: Path) -> IngestResult:
        """Validate, encrypt, and index one uploaded video.

        Args:
            path: User video file.

        Returns:
            IngestResult: Vault recording identity on success.
        """
        try:
            probe = probe_video(Path(path))
        except IngestionError as err:
            return IngestResult(success=False, error=str(err))
        source = Path(path)
        try:
            metadata = self._vault.store_stream(  # type: ignore[attr-defined]
                self._chunks(source),
                duration_seconds=probe.duration_seconds,
                width=probe.width,
                height=probe.height,
                fps=probe.fps,
                frame_count=probe.frame_count,
                camera_index=-1,  # upload sentinel: no camera identity
                codec=probe.codec,
                finalize=False,
            )
            encrypted = self._vault.commit_stream(metadata)  # type: ignore[attr-defined]
        except Exception as err:  # noqa: BLE001 - structured failure result
            logger.error("Ingestion failed for %s: %s", source, err)
            return IngestResult(
                success=False, probe=probe, error=str(err)
            )
        # Origin: uploads carry source='upload' (camera_id stays '').
        try:
            self._db.set_source(metadata.recording_id, "upload")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - source tag is best-effort
            logger.debug("Could not set source=upload", exc_info=True)
        logger.info(
            "Ingested upload %s -> %s", source.name, encrypted
        )
        return IngestResult(
            success=True,
            recording_id=metadata.recording_id,
            encrypted_path=Path(encrypted),
            probe=probe,
        )

    @staticmethod
    def _chunks(source: Path) -> Iterator[bytes]:
        """Yield a file's bytes in bounded blocks.

        Args:
            source: File to read.

        Yields:
            bytes: File blocks.
        """
        with source.open("rb") as handle:
            while block := handle.read(_READ_CHUNK):
                yield block
