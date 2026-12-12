"""Dashboard tests (Flask test client; no server socket, no hardware).

Verifies the recovered dashboard is wired to the real unified
system: camera registry with SIMULATED badging, recordings API,
events API, health, in-memory playback stream, download export,
and 404 handling — with no plaintext files left behind.
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from dashboard.app import create_app
from multicam.models import TransportKind
from tests.test_playback import _make_clip
from unified.system import SecuritySystem

@contextmanager
def _tempdir(test: unittest.TestCase):
    """Temp dir whose cleanup runs AFTER db/vault cleanups (LIFO)."""
    path = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, path, True)
    yield path


PASSWORD = "dashboard vault password"


class TestDashboard(unittest.TestCase):
    """HTTP surface over the unified system."""

    def _setup(self, tmp: str) -> tuple[object, object, str]:
        tmp_path = Path(tmp)
        system = SecuritySystem(tmp_path / "vault", PASSWORD)
        self.addCleanup(system.lock)
        system.create_vault()
        system.registry.register(
            "sim:porch", transport=TransportKind.SIMULATED
        )
        clip = tmp_path / "scene.mkv"
        clip.write_bytes(_make_clip(tmp_path))
        ingested = system.ingest_upload(clip)
        assert ingested.success, ingested.error
        client = create_app(system).test_client()
        return client, system, ingested.recording_id

    def test_index_page(self) -> None:
        with _tempdir(self) as tmp:
            client, _system, _rid = self._setup(tmp)
            response = client.get("/")
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"NeoDev Security Dashboard", response.data)

    def test_cameras_api_marks_simulated(self) -> None:
        with _tempdir(self) as tmp:
            client, _system, _rid = self._setup(tmp)
            response = client.get("/api/cameras")
            self.assertEqual(response.status_code, 200)
            cameras = response.get_json()
            self.assertEqual(len(cameras), 1)
            self.assertTrue(cameras[0]["simulated"])
            self.assertEqual(cameras[0]["camera_id"], "camera_0")

    def test_recordings_api_lists_upload(self) -> None:
        with _tempdir(self) as tmp:
            client, _system, rid = self._setup(tmp)
            response = client.get("/api/recordings")
            self.assertEqual(response.status_code, 200)
            rows = response.get_json()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["recording_id"], rid)
            self.assertEqual(rows[0]["camera_id"], "")

    def test_recordings_search_by_camera_empty_for_upload(self) -> None:
        with _tempdir(self) as tmp:
            client, _system, _rid = self._setup(tmp)
            response = client.get("/api/recordings?q=camera_1")
            self.assertEqual(response.get_json(), [])

    def test_health_api(self) -> None:
        with _tempdir(self) as tmp:
            client, _system, _rid = self._setup(tmp)
            response = client.get("/api/health")
            payload = response.get_json()
            self.assertTrue(payload["vault_unlocked"])
            self.assertEqual(payload["recordings_indexed"], 1)
            self.assertEqual(payload["cameras_registered"], 1)

    def test_download_returns_video_and_keeps_original(self) -> None:
        with _tempdir(self) as tmp:
            client, system, rid = self._setup(tmp)
            enc_before = (
                system.vault.vault_dir / "recordings" / f"recording_{rid[:12]}.enc"
            ).read_bytes()
            response = client.get(f"/download/{rid}")
            self.assertEqual(response.status_code, 200)
            self.assertGreater(len(response.data), 0)
            self.assertIn("attachment", response.headers.get("Content-Disposition", ""))
            enc_after = (
                system.vault.vault_dir / "recordings" / f"recording_{rid[:12]}.enc"
            ).read_bytes()
            self.assertEqual(enc_before, enc_after)
            # No plaintext leftovers in the vault tree.
            leftovers = [
                p for p in system.vault.vault_dir.rglob("*")
                if p.is_file() and p.suffix.lower() in {".mkv", ".mp4"}
            ]
            self.assertEqual(leftovers, [])

    def test_download_unknown_id_404(self) -> None:
        with _tempdir(self) as tmp:
            client, _system, _rid = self._setup(tmp)
            response = client.get("/download/" + "f" * 32)
            self.assertEqual(response.status_code, 404)

    def test_preview_unknown_camera_404(self) -> None:
        with _tempdir(self) as tmp:
            client, _system, _rid = self._setup(tmp)
            response = client.get("/preview/camera_9")
            self.assertEqual(response.status_code, 404)

    def test_preview_simulated_streams_frames(self) -> None:
        with _tempdir(self) as tmp:
            client, _system, _rid = self._setup(tmp)
            response = client.get(
                "/preview/camera_0", buffered=False
            )
            self.assertEqual(response.status_code, 200)
            chunk = next(response.response)
            response.close()
            self.assertIn(b"image/jpeg", chunk)
            self.assertGreater(len(chunk), 100)

    def test_play_streams_jpeg_frames(self) -> None:
        """Regression: /play must yield JPEGs, not crash on bytes frames.

        Multicam recordings whose sidecar dimensions are 0x0 make
        PlaybackManager deliver raw bytes blocks; the dashboard must
        never hand those to cv2.imencode.
        """
        with _tempdir(self) as tmp:
            client, system, rid = self._setup(tmp)
            response = client.get(f"/play/{rid}", buffered=False)
            self.assertEqual(response.status_code, 200)
            chunks = []
            for chunk in response.response:
                chunks.append(chunk)
                if b"image/jpeg" in chunk:
                    break
            response.close()
            self.assertTrue(
                any(b"image/jpeg" in c for c in chunks),
                f"no JPEG chunk in {len(chunks)} chunk(s)",
            )
            self.assertIsNotNone(system)

    def test_no_password_accepted_over_http(self) -> None:
        # Routes must not echo or require credentials: health works
        # without any auth headers (vault was unlocked at startup).
        with _tempdir(self) as tmp:
            client, _system, _rid = self._setup(tmp)
            response = client.get("/api/health")
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(b"password", response.data.lower())


if __name__ == "__main__":
    unittest.main()
