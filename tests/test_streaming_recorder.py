"""Plaintext-free streaming recorder tests (fake FFmpeg, no hardware).

Verifies the §8 acceptance list: no plaintext video file is created,
encoded bytes stream straight into vault encryption, only ``.enc`` +
metadata appear in the vault, encoder/store failures finalize
nothing, multi-chunk encryption works, and retrieval of a streamed
recording is byte-identical to the encoder output.
"""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from camera.camera_manager import CameraManager
from camera.config import CameraConfig
from camera.streaming_recorder import StreamingRecorder
from camera.models import RecordingStatus
from security.encryption_manager import EncryptionManager
from security.models import Argon2idParams
from security.recording_retriever import RecordingRetriever
from security.vault_manager import VaultManager
from tests.test_camera_manager import FakeCapture, FakeFrame
from tests.test_video_recorder import ScriptedClock

FAST = Argon2idParams(time_cost=1, memory_cost_kib=8192, parallelism=1)
PASSWORD = "streaming vault password"
VIDEO_SUFFIXES = {".mp4", ".avi", ".mov", ".mkv", ".webm"}


class _FakeStdin:
    """Collects raw frames written by the recorder."""

    def __init__(self) -> None:
        self.data = bytearray()
        self.closed = False

    def write(self, block: bytes) -> int:
        self.data.extend(block)
        return len(block)

    def close(self) -> None:
        self.closed = True


class FakeProcess:
    """Fake FFmpeg: stdin in, canned encoded bytes out on stdout."""

    def __init__(
        self,
        output: bytes = b"FAKE-MKV-OUTPUT" * 100,
        exit_code: int = 0,
        stderr: bytes = b"",
    ) -> None:
        self.stdin = _FakeStdin()
        self.stdout = io.BytesIO(output)
        self.stderr = io.BytesIO(stderr)
        self._exit_code = exit_code
        self.terminated = False

    def poll(self) -> int | None:
        return None if not self.stdin.closed else self._exit_code

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        return self._exit_code


def _store_path(vault):
    """Wrap store_stream to return the .enc Path (recorder contract)."""

    def _store(chunks, **meta):
        metadata = vault.store_stream(chunks, **meta)
        return vault.recording_path(metadata.recording_id)

    return _store


def _stage(vault):
    """Two-phase store: stage unfinalized (recorder commits on success)."""

    def _store(chunks, **meta):
        return vault.store_stream(chunks, finalize=False, **meta)

    return _store


def _manager(tmp: Path) -> CameraManager:
    return CameraManager(
        CameraConfig(output_dir=tmp / "recordings", verify_frames=1),
        capture_factory=lambda i, b: FakeCapture(),
    )


def _all_video_files(root: Path) -> list[Path]:
    return [
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES
    ]


class TestStreamingHappyPath(unittest.TestCase):
    """No plaintext file; bytes stream into the vault; roundtrip exact."""

    def test_no_plaintext_files_and_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            vault = VaultManager(tmp_path / "vault")
            vault.create(PASSWORD, argon2id=FAST)
            manager = _manager(tmp_path)
            encoded = b"FAKE-MKV-OUTPUT" * 5000  # ~80 KB, multi-chunk at small size
            process = FakeProcess(output=encoded)
            store_box: dict[str, object] = {}

            def store(chunks, **meta):  # noqa: ANN001, ANN202
                metadata = vault.store_stream(chunks, **meta)
                store_box["meta"] = metadata
                return vault.recording_path(metadata.recording_id)

            recorder = StreamingRecorder(
                manager,
                store=store,
                ffmpeg_path="fake-ffmpeg",
                process_factory=lambda cmd: process,
                clock=ScriptedClock(step=0.5),
            )
            result = recorder.record_streaming(duration_seconds=3.0)
            self.assertTrue(result.is_success, result.error)
            self.assertEqual(result.status, RecordingStatus.SUCCESS)
            self.assertIsNone(result.output_path)  # no plaintext by design
            self.assertIsNotNone(result.encrypted_path)
            self.assertGreater(result.frames_captured, 0)
            # Raw frames really reached the encoder stdin.
            self.assertGreater(len(process.stdin.data), 0)
            # No plaintext video anywhere under the temp tree.
            self.assertEqual(_all_video_files(tmp_path), [])
            # Vault contains only .enc + metadata/config.
            vault_files = [
                p for p in (tmp_path / "vault").rglob("*") if p.is_file()
            ]
            suffixes = {p.suffix.lower() for p in vault_files}
            self.assertTrue(suffixes <= {".enc", ".json", ".part"} - {".part"})
            self.assertIn(".enc", suffixes)
            # Retrieve -> byte-identical to encoder output.
            exported = tmp_path / "export.mkv"
            RecordingRetriever(vault).decrypt_recording(
                store_box["meta"].recording_id, exported  # type: ignore[attr-defined]
            )
            self.assertEqual(exported.read_bytes(), encoded)
            self.assertFalse(manager.is_open)
            vault.lock()

    def test_multi_chunk_streaming(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            vault = VaultManager(tmp_path / "vault")
            vault.create(PASSWORD, argon2id=FAST)
            manager = _manager(tmp_path)
            # >2 MiB of encoder output across many small blocks.
            encoded = b"E" * (2 * 1024 * 1024 + 12345)
            process = FakeProcess(output=encoded)
            recorder = StreamingRecorder(
                manager,
                store=_stage(vault), commit_store=vault.commit_stream, discard_store=vault.discard_stream,
                ffmpeg_path="fake-ffmpeg",
                process_factory=lambda cmd: process,
                clock=ScriptedClock(step=0.5),
            )
            result = recorder.record_streaming(duration_seconds=2.0)
            self.assertTrue(result.is_success, result.error)
            meta = vault.list_recordings()[-1]
            self.assertEqual(meta.plaintext_size, len(encoded))
            self.assertGreaterEqual(meta.chunk_count, 3)
            vault.lock()

    def test_encrypt_stream_matches_file_format(self) -> None:
        # encrypt_stream output must decrypt with the standard path
        # (format compatibility with pre-existing vault recordings).
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mgr = EncryptionManager(chunk_size=1024)
            key = b"\x07" * 32
            plain = b"compat-check" * 500
            chunks = [plain[i:i + 100] for i in range(0, len(plain), 100)]
            enc = tmp_path / "s.enc"
            count, size = mgr.encrypt_stream(
                iter(chunks), enc, key, "vaultcompat0000001", "reccompat00000001"
            )
            self.assertEqual(size, len(plain))
            self.assertGreater(count, 1)
            out = tmp_path / "back.bin"
            mgr.decrypt_file(
                enc, out, key, expected_vault_id="vaultcompat0000001"
            )
            self.assertEqual(out.read_bytes(), plain)


class TestStreamingFailures(unittest.TestCase):
    """Encoder/store failures finalize nothing and leave no plaintext."""

    def test_encoder_nonzero_exit_fails_and_finalizes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            vault = VaultManager(tmp_path / "vault")
            vault.create(PASSWORD, argon2id=FAST)
            manager = _manager(tmp_path)
            process = FakeProcess(output=b"x" * 1000, exit_code=1)
            recorder = StreamingRecorder(
                manager,
                store=_stage(vault), commit_store=vault.commit_stream, discard_store=vault.discard_stream,
                ffmpeg_path="fake-ffmpeg",
                process_factory=lambda cmd: process,
                clock=ScriptedClock(step=0.5),
            )
            result = recorder.record_streaming(duration_seconds=2.0)
            self.assertEqual(result.status, RecordingStatus.FAILURE)
            self.assertEqual(vault.list_recordings(), [])
            self.assertEqual(_all_video_files(tmp_path), [])
            self.assertFalse(manager.is_open)
            vault.lock()

    def test_store_failure_leaves_no_vault_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            vault = VaultManager(tmp_path / "vault")
            vault.create(PASSWORD, argon2id=FAST)
            manager = _manager(tmp_path)
            process = FakeProcess(output=b"y" * 5000)

            def broken_store(chunks, **meta):  # noqa: ANN001, ANN202
                raise RuntimeError("disk full")

            recorder = StreamingRecorder(
                manager,
                store=broken_store,
                ffmpeg_path="fake-ffmpeg",
                process_factory=lambda cmd: process,
                clock=ScriptedClock(step=0.5),
            )
            result = recorder.record_streaming(duration_seconds=2.0)
            self.assertEqual(result.status, RecordingStatus.FAILURE)
            self.assertEqual(vault.list_recordings(), [])
            self.assertEqual(_all_video_files(tmp_path), [])
            vault.lock()

    def test_missing_ffmpeg_fails_clearly_without_plaintext_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            manager = _manager(tmp_path)
            recorder = StreamingRecorder(
                manager,
                store=lambda chunks, **kw: None,
                ffmpeg_path=None,
                process_factory=lambda cmd: (_ for _ in ()).throw(
                    AssertionError("must not spawn")
                ),
                clock=ScriptedClock(step=0.5),
            )
            # Force the not-found branch regardless of host installs.
            import camera.streaming_recorder as sr

            original = sr.find_ffmpeg
            sr.find_ffmpeg = lambda: None  # type: ignore[misc]
            try:
                result = recorder.record_streaming(duration_seconds=1.0)
            finally:
                sr.find_ffmpeg = original  # type: ignore[misc]
            self.assertEqual(result.status, RecordingStatus.FAILURE)
            assert result.error is not None
            self.assertIn("Refusing to fall back", result.error)
            self.assertEqual(_all_video_files(tmp_path), [])


class TestRealFFmpegRoundtrip(unittest.TestCase):
    """Real bundled FFmpeg encodes a few frames end-to-end (skipped
    only when no FFmpeg binary exists on the host)."""

    def test_real_ffmpeg_stream_roundtrip(self) -> None:
        from camera.streaming_recorder import find_ffmpeg

        if find_ffmpeg() is None:
            self.skipTest("no FFmpeg binary available")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            vault = VaultManager(tmp_path / "vault")
            vault.create(PASSWORD, argon2id=FAST)
            manager = CameraManager(
                CameraConfig(
                    output_dir=tmp_path / "recordings", verify_frames=1
                ),
                capture_factory=lambda i, b: FakeCapture(),
            )
            recorder = StreamingRecorder(
                manager,
                store=_stage(vault),
                commit_store=vault.commit_stream,
                discard_store=vault.discard_stream,
            )
            result = recorder.record_streaming(duration_seconds=2.0)
            self.assertTrue(result.is_success, result.error)
            self.assertEqual(_all_video_files(tmp_path), [])
            meta = vault.list_recordings()[-1]
            exported = tmp_path / "real.mkv"
            RecordingRetriever(vault).decrypt_recording(
                meta.recording_id, exported
            )
            self.assertGreater(exported.stat().st_size, 0)
            self.assertEqual(
                exported.read_bytes()[:4], b"\x1a\x45\xdf\xa3"
            )  # Matroska magic
            vault.lock()


if __name__ == "__main__":
    unittest.main()
