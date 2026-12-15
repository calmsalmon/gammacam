"""Playback tests: in-memory decode, no plaintext files, auth safety.

Uses a tiny real Matroska clip produced by the bundled FFmpeg from
synthetic frames (no camera), encrypted through the vault, then
played back via PlaybackManager with a collecting frame sink.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from camera.streaming_recorder import find_ffmpeg
from security.models import Argon2idParams
from security.vault_manager import VaultManager
from storage.database_manager import DatabaseManager
from storage.exceptions import PlaybackError, RecordingNotFoundError
from storage.playback_manager import PlaybackManager
from storage.recording_indexer import RecordingIndexer

FAST = Argon2idParams(time_cost=1, memory_cost_kib=8192, parallelism=1)
PASSWORD = "playback vault password"
VIDEO_SUFFIXES = {".mp4", ".avi", ".mov", ".mkv", ".webm"}


def _make_clip(tmp: Path) -> bytes:
    """Encode 30 synthetic frames to Matroska bytes via FFmpeg stdout."""
    import subprocess

    ffmpeg = find_ffmpeg()
    assert ffmpeg is not None
    width, height = 64, 48
    frame = bytes(width * height * 3)
    proc = subprocess.Popen(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "bgr24",
            "-s", f"{width}x{height}", "-r", "10", "-i", "-",
            "-an", "-c:v", "libx264", "-preset", "ultrafast",
            "-f", "matroska", "-",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    out, _ = proc.communicate(frame * 30)
    assert proc.returncode == 0
    return out


class TestPlayback(unittest.TestCase):
    """Direct encrypted playback without plaintext extraction."""

    def _vault_with_clip(
        self, tmp: str
    ) -> tuple[VaultManager, DatabaseManager, RecordingIndexer, str, bytes]:
        tmp_path = Path(tmp)
        vdir = tmp_path / "vault"
        vault = VaultManager(vdir)
        vault.create(PASSWORD, argon2id=FAST)
        db = DatabaseManager(vdir / "database" / "recordings.db")
        db.initialize()
        indexer = RecordingIndexer(db, vdir)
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
        indexer.index_recording(meta)
        return vault, db, indexer, meta.recording_id, payload

    def test_play_streams_frames_without_plaintext_files(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, db, _indexer, rid, _payload = self._vault_with_clip(tmp)
            frames: list[object] = []
            player = PlaybackManager(vault, db, frame_sink=frames.append)
            player.play(rid)
            final = player.wait(timeout=30.0)
            self.assertGreater(len(frames), 0, final.message)
            self.assertEqual(final.message, "completed")
            self.assertGreaterEqual(final.authenticated_chunks, 1)
            # No plaintext video files anywhere in the temp tree.
            stray = [
                p
                for p in Path(tmp).rglob("*")
                if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES
            ]
            self.assertEqual(stray, [])
            # Encrypted original untouched.
            enc = vault.recording_path(rid)
            self.assertTrue(enc.exists())
            vault.lock()
            db.close()

    def test_play_unknown_id_raises(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, db, _i, _rid, _p = self._vault_with_clip(tmp)
            player = PlaybackManager(vault, db, frame_sink=lambda f: None)
            with self.assertRaises(RecordingNotFoundError):
                player.play("f" * 32)
            vault.lock()
            db.close()

    def test_play_locked_vault_raises(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, db, _i, rid, _p = self._vault_with_clip(tmp)
            vault.lock()
            player = PlaybackManager(vault, db, frame_sink=lambda f: None)
            with self.assertRaises(Exception):
                player.play(rid)
            db.close()

    def test_tampered_recording_fails_authentication(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg available")
        with tempfile.TemporaryDirectory() as tmp:
            vault, db, _i, rid, _p = self._vault_with_clip(tmp)
            enc = vault.recording_path(rid)
            data = bytearray(enc.read_bytes())
            data[len(data) // 2] ^= 0xFF
            enc.write_bytes(bytes(data))
            frames: list[object] = []
            player = PlaybackManager(vault, db, frame_sink=frames.append)
            player.play(rid)
            final = player.wait(timeout=30.0)
            self.assertIn("fail", final.message)
            vault.lock()
            db.close()

    def test_stop_is_safe_when_idle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp) / "vault"
            vault = VaultManager(vdir)
            vault.create(PASSWORD, argon2id=FAST)
            db = DatabaseManager(vdir / "database" / "recordings.db")
            db.initialize()
            player = PlaybackManager(vault, db, frame_sink=lambda f: None)
            player.stop()  # must not raise
            self.assertFalse(player.status.is_playing)
            vault.lock()
            db.close()


if __name__ == "__main__":
    unittest.main()
