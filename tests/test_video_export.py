"""Video export tests (spec §7): success, preservation, safety.

Fixtures reuse the playback test's real Matroska clip builder so
exports are validated against a genuinely decodable stream.
"""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from security.models import Argon2idParams
from security.video_export import (
    ExportStatus,
    detected_container_suffix,
    export_recording,
)
from security.vault_manager import VaultManager
from tests.test_playback import _make_clip, find_ffmpeg

FAST = Argon2idParams(time_cost=1, memory_cost_kib=8192, parallelism=1)
PASSWORD = "export vault password"


def _vault_with_clip(
    tmp: str,
) -> tuple[VaultManager, object, bytes, Path]:
    """Create a vault holding one real Matroska recording."""
    tmp_path = Path(tmp)
    vdir = tmp_path / "vault"
    vault = VaultManager(vdir)
    vault.create(PASSWORD, argon2id=FAST)
    payload = _make_clip(tmp_path)
    meta = vault.store_stream(
        iter([payload[i:i + 4096] for i in range(0, len(payload), 4096)]),
        duration_seconds=3.0,
        width=64,
        height=48,
        fps=10.0,
        frame_count=30,
        camera_index=0,
        codec="libx264",
        finalize=True,
    )
    return vault, meta, payload, vault.recording_path(meta.recording_id)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestContainerSniffing(unittest.TestCase):
    """Extension/container inference from magic bytes."""

    def test_matroska_magic(self) -> None:
        self.assertEqual(detected_container_suffix(b"\x1a\x45\xdf\xa3rest"), ".mkv")

    def test_mp4_ftyp(self) -> None:
        data = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 8
        self.assertEqual(detected_container_suffix(data), ".mp4")

    def test_avi_riff(self) -> None:
        self.assertEqual(
            detected_container_suffix(b"RIFF\x00\x00\x00\x00AVI "), ".avi"
        )

    def test_unknown(self) -> None:
        self.assertEqual(detected_container_suffix(b"hello world!"), "")


class TestExportSuccess(unittest.TestCase):
    """Happy-path exports preserve the original stream exactly."""

    def test_successful_export_preserves_bytes_and_resolution(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, meta, payload, _enc = _vault_with_clip(tmp)
            dest = Path(tmp) / "downloads" / "clip.mkv"
            result = export_recording(vault, meta.recording_id, dest)  # type: ignore[attr-defined]
            self.assertIs(result.status, ExportStatus.SUCCESS, result.error)
            self.assertTrue(result.is_success)
            assert result.destination is not None
            self.assertEqual(result.destination.read_bytes(), payload)
            self.assertEqual(result.file_size_bytes, len(payload))
            self.assertEqual(result.container, "mkv")
            self.assertEqual((result.width, result.height), (64, 48))
            self.assertEqual(result.codec, "libx264")
            vault.lock()

    def test_extension_corrected_to_actual_container(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, meta, _payload, _enc = _vault_with_clip(tmp)
            dest = Path(tmp) / "wrong.mp4"  # actually Matroska content
            result = export_recording(vault, meta.recording_id, dest)  # type: ignore[attr-defined]
            self.assertTrue(result.is_success, result.error)
            assert result.destination is not None
            self.assertEqual(result.destination.suffix, ".mkv")
            vault.lock()

    def test_original_encrypted_file_unchanged(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, meta, _payload, enc_path = _vault_with_clip(tmp)
            before = _sha256(enc_path)
            result = export_recording(
                vault, meta.recording_id, Path(tmp) / "out.mkv"  # type: ignore[attr-defined]
            )
            self.assertTrue(result.is_success, result.error)
            self.assertEqual(_sha256(enc_path), before)
            vault.lock()

    def test_export_is_playable(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, meta, _payload, _enc = _vault_with_clip(tmp)
            dest = Path(tmp) / "playable.mkv"
            result = export_recording(vault, meta.recording_id, dest)  # type: ignore[attr-defined]
            self.assertTrue(result.is_success, result.error)
            import cv2

            capture = cv2.VideoCapture(str(dest))
            self.assertTrue(capture.isOpened())
            ok, frame = capture.read()
            self.assertTrue(ok)
            self.assertEqual(frame.shape[:2], (48, 64))
            capture.release()
            vault.lock()


class TestExportFailures(unittest.TestCase):
    """Invalid ids, tampering, bad destinations — no residue."""

    def test_unknown_recording_id_fails_cleanly(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, _meta, _payload, _enc = _vault_with_clip(tmp)
            dest = Path(tmp) / "nope.mkv"
            result = export_recording(vault, "f" * 32, dest)
            self.assertIs(result.status, ExportStatus.FAILURE)
            self.assertFalse(dest.exists())
            self.assertEqual(list(Path(tmp).rglob(".export-*")), [])
            vault.lock()

    def test_corrupted_recording_rejected_no_output(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, meta, _payload, enc_path = _vault_with_clip(tmp)
            data = bytearray(enc_path.read_bytes())
            data[len(data) // 2] ^= 0xFF
            enc_path.write_bytes(bytes(data))
            dest = Path(tmp) / "out.mkv"
            result = export_recording(vault, meta.recording_id, dest)  # type: ignore[attr-defined]
            self.assertIs(result.status, ExportStatus.FAILURE)
            self.assertFalse(dest.exists())
            self.assertEqual(list(Path(tmp).rglob(".export-*")), [])
            self.assertEqual(list(Path(tmp).rglob("*.part")), [])
            vault.lock()

    def test_existing_destination_not_overwritten_without_flag(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, meta, _payload, _enc = _vault_with_clip(tmp)
            dest = Path(tmp) / "exists.mkv"
            dest.write_bytes(b"precious")
            refused = export_recording(vault, meta.recording_id, dest)  # type: ignore[attr-defined]
            self.assertIs(refused.status, ExportStatus.FAILURE)
            self.assertEqual(dest.read_bytes(), b"precious")
            allowed = export_recording(
                vault, meta.recording_id, dest, overwrite=True  # type: ignore[attr-defined]
            )
            self.assertTrue(allowed.is_success, allowed.error)
            self.assertNotEqual(dest.read_bytes(), b"precious")
            vault.lock()

    def test_invalid_destination_directory_is_failure_result(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, meta, _payload, _enc = _vault_with_clip(tmp)
            blocker = Path(tmp) / "blocker"
            blocker.write_bytes(b"i am a file")
            result = export_recording(
                vault, meta.recording_id, blocker / "clip.mkv"  # type: ignore[attr-defined]
            )
            self.assertIs(result.status, ExportStatus.FAILURE)
            vault.lock()

    def test_locked_vault_export_fails(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, meta, _payload, _enc = _vault_with_clip(tmp)
            vault.lock()
            dest = Path(tmp) / "locked.mkv"
            result = export_recording(vault, meta.recording_id, dest)  # type: ignore[attr-defined]
            self.assertIs(result.status, ExportStatus.FAILURE)
            self.assertFalse(dest.exists())


class TestExportDoesNotBreakIndex(unittest.TestCase):
    """Exporting leaves search/index/recovery fully functional."""

    def test_index_still_consistent_after_export(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            from storage.database_manager import DatabaseManager
            from storage.recording_indexer import RecordingIndexer
            from storage.recording_search import RecordingSearch

            vault, meta, _payload, _enc = _vault_with_clip(tmp)
            db = DatabaseManager(vault.vault_dir / "database" / "recordings.db")
            db.initialize()
            indexer = RecordingIndexer(db, vault.vault_dir)
            indexer.index_recording(meta)  # type: ignore[arg-type]
            result = export_recording(
                vault, meta.recording_id, Path(tmp) / "x.mkv"  # type: ignore[attr-defined]
            )
            self.assertTrue(result.is_success, result.error)
            found = RecordingSearch(db).search()
            self.assertEqual(found.total, 1)
            report = indexer.recover()
            self.assertTrue(report.is_clean, report)
            vault.lock()
            db.close()


if __name__ == "__main__":
    unittest.main()
