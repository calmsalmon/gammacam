"""Integration: camera recording -> automatic vault encryption -> retrieval.

Uses the fake capture/writer/clock from the camera tests, so no
hardware is involved and no real 10-second wait occurs.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from camera.camera_manager import CameraManager
from camera.config import CameraConfig
from camera.models import RecordingStatus
from camera.video_recorder import VideoRecorder
from security.models import Argon2idParams
from security.recording_retriever import RecordingRetriever
from security.vault_manager import VaultManager
from tests.test_camera_manager import FakeCapture, FakeFrame
from tests.test_video_recorder import FakeWriter, ScriptedClock

FAST = Argon2idParams(time_cost=1, memory_cost_kib=8192, parallelism=1)
PASSWORD = "integration vault password"


def _writer(filename: str, codec: int, fps: float, size: tuple[int, int]) -> FakeWriter:
    return FakeWriter(filename, codec, fps, size)


class TestCameraVaultIntegration(unittest.TestCase):
    """Existing recorder + new vault hook, end to end."""

    def test_recorded_clip_is_encrypted_and_retrievable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            vault = VaultManager(tmp_path / "vault")
            vault.create(PASSWORD, argon2id=FAST)

            capture = FakeCapture(frames=[FakeFrame()])
            cam_config = CameraConfig(
                output_dir=tmp_path / "recordings", verify_frames=1
            )
            manager = CameraManager(
                cam_config, capture_factory=lambda i, b: capture
            )

            def store_in_vault(result):  # noqa: ANN202 - test helper
                assert result.output_path is not None
                metadata = vault.store_recording(
                    result.output_path,
                    duration_seconds=result.actual_duration_seconds,
                    width=result.width,
                    height=result.height,
                    fps=result.actual_fps,
                    frame_count=result.frames_captured,
                    camera_index=result.camera_index,
                    codec=result.codec,
                )
                return vault.recording_path(metadata.recording_id)

            recorder = VideoRecorder(
                manager,
                writer_factory=_writer,
                clock=ScriptedClock(step=1.0),
                on_recorded=store_in_vault,
            )
            result = recorder.record(duration_seconds=10.0)
            self.assertTrue(result.is_success, result.error)
            self.assertEqual(result.status, RecordingStatus.SUCCESS)
            self.assertIsNotNone(result.encrypted_path)
            assert result.encrypted_path is not None
            self.assertTrue(result.encrypted_path.exists())
            self.assertEqual(result.encrypted_path.suffix, ".enc")
            # Camera released after recording.
            self.assertFalse(manager.is_open)

            records = vault.list_recordings()
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].width, 1280)

            exported = tmp_path / "export.mp4"
            RecordingRetriever(vault).decrypt_recording(
                records[0].recording_id, exported
            )
            self.assertEqual(
                exported.read_bytes(), result.output_path.read_bytes()  # type: ignore[union-attr]
            )
            vault.lock()

    def test_hook_failure_does_not_lose_recording(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            manager = CameraManager(
                CameraConfig(
                    output_dir=tmp_path / "recordings", verify_frames=1
                ),
                capture_factory=lambda i, b: FakeCapture(),
            )

            def broken_hook(result):  # noqa: ANN202
                raise RuntimeError("vault unavailable")

            recorder = VideoRecorder(
                manager,
                writer_factory=_writer,
                clock=ScriptedClock(step=1.0),
                on_recorded=broken_hook,
            )
            result = recorder.record(duration_seconds=3.0)
            self.assertTrue(result.is_success, result.error)
            self.assertIsNone(result.encrypted_path)

    def test_no_hook_keeps_existing_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            manager = CameraManager(
                CameraConfig(
                    output_dir=tmp_path / "recordings", verify_frames=1
                ),
                capture_factory=lambda i, b: FakeCapture(),
            )
            recorder = VideoRecorder(
                manager,
                writer_factory=_writer,
                clock=ScriptedClock(step=1.0),
            )
            result = recorder.record(duration_seconds=3.0)
            self.assertTrue(result.is_success, result.error)
            self.assertIsNone(result.encrypted_path)


if __name__ == "__main__":
    unittest.main()
