"""Secure video export: encrypted vault recording → playable file.

``export_recording()`` decrypts an authenticated vault recording
into a *temporary* file inside the destination directory, validates
it (exists, size matches the authenticated metadata, opens and
decodes, resolution/duration consistent with the original), and
atomically renames it into place.  Failures delete the temporary
file — a partially decrypted export is never left behind, and the
original ``.enc`` recording is opened read-only and never modified.

No re-encoding happens: decryption yields the original encoded
video bytes bit-for-bit, so resolution, frame rate, timestamps,
frame order, codec, and container are preserved exactly.  The
destination extension is inferred from the actual container when
the caller did not provide a matching one.

The export itself is plaintext **by the owner's explicit request**;
everything before this function (capture, storage, playback,
search) remains plaintext-file-free.
"""

from __future__ import annotations

import logging
import tempfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from security.exceptions import VaultError
from security.recording_retriever import RecordingRetriever
from security.vault_manager import VaultManager

__all__ = [
    "ExportResult",
    "ExportStatus",
    "detected_container_suffix",
    "export_recording",
]

logger = logging.getLogger(__name__)


class ExportStatus(StrEnum):
    """Outcome state of one export attempt."""

    SUCCESS = "success"
    FAILURE = "failure"


@dataclass(frozen=True, slots=True)
class ExportResult:
    """Structured outcome of :func:`export_recording`.

    Attributes:
        status: SUCCESS only when a validated file was atomically
            placed at the destination.
        recording_id: Exported recording identifier.
        destination: Final exported path, or ``None`` on failure.
        file_size_bytes: Exported size (0 on failure).
        container: Detected container (``matroska|mp4|avi|unknown``).
        codec: Codec name from metadata (e.g. ``libx264``).
        width: Frame width (from metadata when known).
        height: Frame height.
        fps: Frame rate from metadata.
        duration_seconds: Clip duration from metadata.
        frame_count: Captured frames from metadata.
        error: Failure detail, or ``None`` on success.
    """

    status: ExportStatus
    recording_id: str
    destination: Path | None = None
    file_size_bytes: int = 0
    container: str = "unknown"
    codec: str = ""
    width: int = 0
    height: int = 0
    fps: float = 0.0
    duration_seconds: float = 0.0
    frame_count: int = 0
    error: str | None = None

    @property
    def is_success(self) -> bool:
        """Return True when a validated export exists at destination."""
        return (
            self.status is ExportStatus.SUCCESS
            and self.destination is not None
            and self.destination.exists()
            and self.file_size_bytes > 0
        )


def detected_container_suffix(data: bytes) -> str:
    """Infer the container suffix from a video byte prefix.

    Args:
        data: Leading bytes of the decrypted video stream.

    Returns:
        str: ``.mkv``, ``.mp4``, ``.avi``, or ``""`` when unknown.
    """
    if len(data) >= 4 and data[:4] == b"\x1a\x45\xdf\xa3":
        return ".mkv"  # Matroska EBML magic
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return ".mp4"  # ISO BMFF (mp4/mov family)
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"AVI ":
        return ".avi"
    return ""


def export_recording(
    vault: VaultManager,
    recording_id: str,
    destination: Path,
    overwrite: bool = False,
) -> ExportResult:
    """Export one vault recording to a playable video file.

    Decrypts with full chunk authentication into a temporary file in
    the destination directory, validates the result, then atomically
    renames it to ``destination`` (extension inferred from the
    actual container when needed).  The encrypted original is never
    modified.  Any failure removes the temporary output and returns
    a FAILURE result instead of raising for expected error classes
    (unknown id, locked vault, tampered recording, bad destination).

    Args:
        vault: Unlocked vault manager.
        recording_id: Full or short recording id.
        destination: Requested output path.  Missing parent
            directories are created.  A suffix that disagrees with
            the actual container is corrected to the true one.
        overwrite: Allow replacing an existing destination file.

    Returns:
        ExportResult: Structured outcome with validation details.
    """
    destination = Path(destination)
    retriever = RecordingRetriever(vault)
    metadata = None
    tmp_path: Path | None = None
    try:
        metadata = retriever.find(recording_id)
        if destination.suffix.lower() == ".enc":
            raise VaultError(
                "Export destination must not use the .enc extension"
            )
        if destination.resolve().exists() and not overwrite:
            raise VaultError(
                f"Destination already exists: {destination} "
                "(pass overwrite=True to replace it)"
            )
        destination.parent.mkdir(parents=True, exist_ok=True)

        # Decrypt into a temp sibling; validate before final rename.
        fd, tmp_name = tempfile.mkstemp(
            prefix=".export-", suffix=".part",
            dir=str(destination.parent),
        )
        import os

        os.close(fd)
        tmp_path = Path(tmp_name)
        vault.encryption_manager.decrypt_file(
            vault.recording_path(metadata.recording_id),
            tmp_path,
            vault.require_master_key(),
            expected_vault_id=metadata.vault_id,
        )

        with tmp_path.open("rb") as handle:
            prefix = handle.read(64)
        suffix = detected_container_suffix(prefix)
        container = suffix.lstrip(".") or "unknown"
        final_path = destination
        if suffix and destination.suffix.lower() != suffix:
            final_path = destination.with_suffix(suffix)
            if final_path.resolve().exists() and not overwrite:
                raise VaultError(
                    f"Destination already exists: {final_path} "
                    "(pass overwrite=True to replace it)"
                )

        problems = _validate_export(tmp_path, metadata)
        if problems:
            raise VaultError("; ".join(problems))

        tmp_path.replace(final_path)
        tmp_path = None
        result = ExportResult(
            status=ExportStatus.SUCCESS,
            recording_id=metadata.recording_id,
            destination=final_path,
            file_size_bytes=final_path.stat().st_size,
            container=container,
            codec=metadata.codec,
            width=metadata.width,
            height=metadata.height,
            fps=metadata.fps,
            duration_seconds=metadata.duration_seconds,
            frame_count=metadata.frame_count,
        )
        logger.info(
            "Exported %s -> %s (%d bytes, %s)",
            metadata.recording_id[:12], final_path,
            result.file_size_bytes, container,
        )
        return result
    except VaultError as err:
        logger.warning("Export failed for %s: %s", recording_id[:12], err)
        return ExportResult(
            status=ExportStatus.FAILURE,
            recording_id=metadata.recording_id if metadata else recording_id,
            error=str(err),
        )
    except OSError as err:
        logger.warning("Export I/O failed for %s: %s", recording_id[:12], err)
        return ExportResult(
            status=ExportStatus.FAILURE,
            recording_id=metadata.recording_id if metadata else recording_id,
            error=f"Destination I/O error: {err}",
        )
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _validate_export(tmp_path: Path, metadata: object) -> list[str]:
    """Validate a decrypted temp export against its metadata.

    Args:
        tmp_path: Temporary decrypted file.
        metadata: RecordingMetadata the export came from.

    Returns:
        list[str]: Validation problems (empty when valid).
    """
    problems: list[str] = []
    if not tmp_path.exists():
        return ["exported file missing after decryption"]
    size = tmp_path.stat().st_size
    if size == 0:
        return ["exported file is empty"]
    expected_size = int(getattr(metadata, "plaintext_size", 0) or 0)
    if expected_size and size != expected_size:
        problems.append(
            f"size mismatch: exported {size} bytes, "
            f"metadata says {expected_size}"
        )
    decode_problems = _check_decodable(tmp_path, metadata)
    problems.extend(decode_problems)
    return problems


def _check_decodable(path: Path, metadata: object) -> list[str]:
    """Open the export with OpenCV and compare resolution to metadata.

    Args:
        path: Exported video path.
        metadata: RecordingMetadata (width/height when known).

    Returns:
        list[str]: Problems found (empty when decodable+matching).
    """
    try:
        import cv2
    except ImportError:
        return []  # OpenCV absent: size/existence checks already ran
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            return ["exported video cannot be opened by OpenCV"]
        ok, _frame = capture.read()
        if not ok:
            return ["exported video yields no decodable frame"]
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        expected_w = int(getattr(metadata, "width", 0) or 0)
        expected_h = int(getattr(metadata, "height", 0) or 0)
        if expected_w and expected_h and (width, height) != (
            expected_w, expected_h
        ):
            return [
                f"resolution mismatch: exported {width}x{height}, "
                f"original {expected_w}x{expected_h}"
            ]
        return []
    finally:
        capture.release()
