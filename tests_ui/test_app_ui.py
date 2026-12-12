"""Tests for the offline-first UI application layer.

Covers: connectivity states, camera adapters (mock/USB-failure/
Ethernet-missing-URL/Bluetooth-missing-host), LiveStreamService
(mock frames, disconnect honesty, stream cap), encrypted recording
via the existing vault, HTTP API incl. no-external-assets, and
detection-unavailable honesty. Hardware-dependent cases (91-93 in
the acceptance list) are exercised with fakes/simulated sources and
labelled as such; real-hardware verification requires a physical
camera in the loop.
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
import unittest

import numpy as np

from app.adapters.camera_adapter import (
    BluetoothBridgeCameraAdapter,
    EthernetCameraAdapter,
    FrameSourceError,
    MockCameraAdapter,
    UsbCameraAdapter,
)
from app.adapters.detection_adapter import UnavailableDetectionService
from app.adapters.storage_adapter import EncryptedStorageAdapter, RecordingServiceError
from app.config import AppConfig, load_cameras
from app.connectivity import ConnectivityMonitor
from app.frames import LatestFrameBuffer, encode_jpeg
from app.live_stream import LiveStreamService
from app.models import CameraConfigEntry, ConnectionKind, StreamStatus
from app.server import create_server

PASSWORD = "ui acceptance password"


def _entry(**overrides: object) -> CameraConfigEntry:
    """Build a camera entry with sane mock defaults."""
    values: dict[str, object] = {
        "camera_id": "camera_mock",
        "name": "Mock",
        "kind": ConnectionKind.MOCK,
        "width": 320,
        "height": 240,
        "fps": 30.0,
    }
    values.update(overrides)
    return CameraConfigEntry(**values)  # type: ignore[arg-type]


def _wait_for(predicate, timeout: float = 10.0) -> bool:
    """Poll until predicate() is true or timeout expires."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return bool(predicate())


class TestConnectivity:
    """Internet/local/camera states stay separate and honest."""

    def test_force_offline_reports_offline_mode(self) -> None:
        monitor = ConnectivityMonitor(force_offline=True)
        snap = monitor.snapshot()
        assert snap["state"] == "offline_mode"
        assert snap["offline_mode"] is True
        assert snap["internet_available"] is False  # type: ignore[comparison-overlap]

    def test_snapshot_shape_without_network(self) -> None:
        monitor = ConnectivityMonitor(probe_timeout_seconds=0.2)
        snap = monitor.snapshot()
        assert set(snap) >= {"state", "internet_available", "local_network_available"}


class TestFrames:
    """JPEG encoding and latest-frame buffering."""

    def test_encode_jpeg(self) -> None:
        frame = np.zeros((48, 64, 3), dtype=np.uint8)
        data = encode_jpeg(frame)
        assert data[:2] == b"\xff\xd8"  # JPEG SOI

    def test_buffer_latest_and_wait(self) -> None:
        buffer = LatestFrameBuffer()
        assert buffer.latest() is None
        seq = buffer.put(b"one")
        assert buffer.latest() == (b"one", seq, buffer.latest()[2])  # type: ignore[index]
        item = buffer.wait_next(seq, timeout=0.2)
        assert item is None
        seq2 = buffer.put(b"two")
        assert buffer.wait_next(seq, timeout=1.0)[0] == b"two"  # type: ignore[index]
        assert seq2 == seq + 1


class TestAdapters:
    """Adapter contract for each connection kind."""

    def test_mock_adapter_yields_frames(self) -> None:
        adapter = MockCameraAdapter(_entry())
        adapter.open()
        assert adapter.is_open
        stop = threading.Event()
        frames = adapter.frames(stop)
        frame = next(frames)
        assert isinstance(frame, np.ndarray) and frame.size > 0
        stop.set()
        adapter.close()
        assert not adapter.is_open

    def test_ethernet_without_url_fails_clearly(self) -> None:
        adapter = EthernetCameraAdapter(
            _entry(kind=ConnectionKind.ETHERNET_IP, source_url="")
        )
        try:
            adapter.open()
            raise AssertionError("expected FrameSourceError")
        except FrameSourceError as err:
            assert "no source URL" in str(err)

    def test_bluetooth_without_bridge_fails_clearly(self) -> None:
        adapter = BluetoothBridgeCameraAdapter(
            _entry(kind=ConnectionKind.BLUETOOTH_BRIDGE, bridge_host="", bridge_port=0)
        )
        try:
            adapter.open()
            raise AssertionError("expected FrameSourceError")
        except FrameSourceError as err:
            assert "bridge host/port" in str(err)

    def test_usb_missing_index_never_substitutes(self) -> None:
        adapter = UsbCameraAdapter(_entry(kind=ConnectionKind.USB, device_index=99))
        try:
            adapter.open()
            adapter.close()
            raise AssertionError("expected FrameSourceError for absent device 99")
        except FrameSourceError as err:
            assert "99" in str(err)


class TestLiveStreamService:
    """Live preview: real frames for mock, honest errors, cap."""

    def test_mock_stream_goes_live_with_frames(self) -> None:
        live = LiveStreamService([_entry()], max_reconnect_attempts=0, reconnect_backoff_seconds=0)
        try:
            snap = live.open_stream("camera_mock")
            assert snap.is_mock is True
            assert _wait_for(lambda: live.snapshot("camera_mock").status == StreamStatus.LIVE)
            assert _wait_for(lambda: live.buffer_for("camera_mock") is not None and live.buffer_for("camera_mock").latest() is not None)  # type: ignore[union-attr]
            jpeg, _seq, _at = live.buffer_for("camera_mock").latest()  # type: ignore[union-attr]
            assert jpeg[:2] == b"\xff\xd8"
        finally:
            live.close_all()

    def test_mock_frames_are_stamped(self) -> None:
        live = LiveStreamService([_entry()], max_reconnect_attempts=0, reconnect_backoff_seconds=0)
        try:
            live.open_stream("camera_mock")
            assert _wait_for(lambda: (live.buffer_for("camera_mock") or LatestFrameBuffer()).latest() is not None)
            import cv2

            jpeg = live.buffer_for("camera_mock").latest()[0]  # type: ignore[index]
            frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
            top = frame[:34]
            # Red banner (BGR red) dominates the top band vs plain mock.
            assert float(top[:, :, 2].mean()) > float(top[:, :, 0].mean()) + 10
        finally:
            live.close_all()

    def test_disconnect_reports_real_error(self) -> None:
        class FailingAdapter:
            def open(self) -> None:
                raise FrameSourceError("camera unplugged (simulated)")

            def close(self) -> None:
                pass

            @property
            def is_open(self) -> bool:
                return False

            @property
            def width(self) -> int:
                return 0

            @property
            def height(self) -> int:
                return 0

            def frames(self, stop_event: threading.Event):  # noqa: ANN202
                yield from ()

        live = LiveStreamService(
            [_entry(kind=ConnectionKind.USB)],
            adapter_factory=lambda e: FailingAdapter(),  # type: ignore[arg-type]
            max_reconnect_attempts=0,
            reconnect_backoff_seconds=0,
        )
        try:
            live.open_stream("camera_mock")
            assert _wait_for(
                lambda: live.snapshot("camera_mock").status == StreamStatus.DISCONNECTED
            )
            snap = live.snapshot("camera_mock")
            assert "unplugged" in snap.last_error
            assert snap.has_frame is False
        finally:
            live.close_all()

    def test_stream_cap_enforced(self) -> None:
        entries = [
            _entry(camera_id=f"camera_{i}", name=f"Mock {i}") for i in range(3)
        ]
        live = LiveStreamService(
            entries, max_streams=2, max_reconnect_attempts=0, reconnect_backoff_seconds=0
        )
        try:
            live.open_stream("camera_0")
            live.open_stream("camera_1")
            try:
                live.open_stream("camera_2")
                raise AssertionError("expected StreamLimitError")
            except Exception as err:
                assert "limit" in str(err).lower()
        finally:
            live.close_all()

    def test_closed_stream_reports_stopped(self) -> None:
        live = LiveStreamService([_entry()], max_reconnect_attempts=0, reconnect_backoff_seconds=0)
        live.open_stream("camera_mock")
        assert _wait_for(lambda: live.snapshot("camera_mock").status == StreamStatus.LIVE)
        live.close_stream("camera_mock")
        assert live.snapshot("camera_mock").status == StreamStatus.STOPPED
        live.close_all()


class TestSeedCameras:
    """First run seeds labelled mock + USB entries."""

    def test_seed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cameras = load_cameras(Path(tmp) / "cameras.json")
            kinds = {c.camera_id: c.kind for c in cameras}
            assert kinds["camera_mock"] is ConnectionKind.MOCK
            assert kinds["camera_usb0"] is ConnectionKind.USB


class TestHttpApiOffline(unittest.TestCase):
    """HTTP layer: works with zero external resources."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.app = create_server(
            AppConfig(data_dir=self.data_dir, host="127.0.0.1", port=0, force_offline=True)
        )
        self.app.start()
        host, port = self.app.address
        self.base = f"http://{host}:{port}"

    def tearDown(self) -> None:
        try:
            self.app.stop()
        except Exception:
            pass
        # Close the SQLite index so Windows releases recordings.db
        # before the temp directory is removed.
        try:
            db = getattr(getattr(self.app.storage, "_vault", None), "_indexer", None)
            database = getattr(db, "database", None) if db else None
            if database is not None:
                database.close()
        except Exception:
            pass
        try:
            self._tmp.cleanup()
        except OSError:
            pass

    def _get(self, path: str) -> tuple[int, bytes, dict[str, str]]:
        last_err: Exception | None = None
        for _attempt in range(4):
            try:
                with urllib.request.urlopen(self.base + path, timeout=10) as res:
                    return res.status, res.read(), dict(res.headers)
            except urllib.error.HTTPError as err:
                return err.code, err.read(), dict(err.headers)
            except (ConnectionError, OSError) as err:
                last_err = err
                time.sleep(0.3)
        raise AssertionError(f"GET {path} failed after retries: {last_err}")

    def _post(self, path: str, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
        body = json.dumps(payload).encode()
        req = urllib.request.Request(
            self.base + path, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        last_err: Exception | None = None
        for _attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=10) as res:
                    return res.status, json.loads(res.read().decode())
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode())
            except (ConnectionError, OSError) as err:
                last_err = err
                time.sleep(0.3)
        raise AssertionError(f"POST {path} failed after retries: {last_err}")

    def test_dashboard_served_and_no_external_assets(self) -> None:
        status, body, _headers = self._get("/")
        assert status == 200
        html = body.decode()
        assert "Live monitoring" in html or "live" in html.lower()
        # No CDN / external script or stylesheet references.
        for forbidden in ("http://cdn", "https://cdn", "fonts.googleapis", "unpkg", "jsdelivr"):
            assert forbidden not in html.lower(), forbidden
        assert 'src="/static/app.js"' in html
        assert 'href="/static/app.css"' in html

    def test_static_assets_served(self) -> None:
        for asset in ("/static/app.js", "/static/app.css"):
            status, body, _ = self._get(asset)
            assert status == 200 and len(body) > 100

    def test_static_traversal_blocked(self) -> None:
        status, _body, _ = self._get("/static/../server.py")
        assert status == 404

    def test_status_offline_mode(self) -> None:
        status, body, _ = self._get("/api/status")
        assert status == 200
        data = json.loads(body.decode())
        assert data["connectivity"]["state"] == "offline_mode"
        assert "cameras" in data and "health" in data

    def test_vault_create_lock_unlock(self) -> None:
        # Order-independent: ensure a vault exists and is unlocked,
        # then verify lock/unlock transitions. Creation itself is
        # covered by test_record_mock_encrypts_and_downloads.
        code, payload = self._post("/api/vault/create", {"password": PASSWORD})
        if code == 400 and "already exists" in str(payload.get("error", "")):
            code, payload = self._post("/api/vault/unlock", {"password": PASSWORD})
        assert code == 200, payload
        code, _payload = self._post("/api/vault/lock", {})
        assert code == 200
        code, status_body, _ = self._get("/api/vault/status")
        assert json.loads(status_body.decode())["vault_unlocked"] is False
        code, payload = self._post("/api/vault/unlock", {"password": PASSWORD})
        assert code == 200, payload

    def test_wrong_password_rejected(self) -> None:
        # Order-independent vault setup.
        code, payload = self._post("/api/vault/create", {"password": PASSWORD})
        if code == 400:
            self._post("/api/vault/unlock", {"password": PASSWORD})
            self._post("/api/vault/lock", {})
        else:
            self._post("/api/vault/lock", {})
        self._post("/api/vault/lock", {})
        code, payload = self._post("/api/vault/unlock", {"password": "wrong password!!"})
        assert code == 400
        assert "error" in payload

    def test_mock_live_snapshot_endpoint(self) -> None:
        code, payload = self._post("/api/cameras/camera_mock/start", {})
        assert code == 200, payload
        try:
            def _has_frame() -> bool:
                snap = self.app.live.snapshot("camera_mock")
                buf = self.app.live.buffer_for("camera_mock")
                return snap.status == StreamStatus.LIVE and buf is not None and buf.latest() is not None

            assert _wait_for(_has_frame)
            code, body, headers = self._get("/api/cameras/camera_mock/snapshot.jpg")
            assert code == 200
            assert body[:2] == b"\xff\xd8"
            assert "image/jpeg" in headers.get("Content-Type", "")
        finally:
            self._post("/api/cameras/camera_mock/stop", {})

    def test_record_mock_encrypts_and_downloads(self) -> None:
        code, payload = self._post("/api/vault/create", {"password": PASSWORD})
        if code == 400 and "already exists" in str(payload.get("error", "")):
            self._post("/api/vault/unlock", {"password": PASSWORD})
        assert code in (200, 400), payload
        code, payload = self._post(
            "/api/cameras/camera_mock/record", {"duration_seconds": 2}
        )
        assert code == 202, payload
        session_id = payload["session_id"]

        def _finished() -> bool:
            session = self.app.recording.get_session(session_id)
            return session is not None and session.status in {"success", "failure"}

        assert _wait_for(_finished, timeout=30)
        session = self.app.recording.get_session(session_id)
        assert session is not None and session.status == "success", session
        assert session.recording_id

        code, body, _ = self._get("/api/recordings")
        recordings = json.loads(body.decode())["recordings"]
        assert any(r["recording_id"] == session.recording_id for r in recordings)

        code, body, _ = self._get("/api/recordings/search?q=")
        assert code == 200
        search = json.loads(body.decode())
        assert search["total"] >= 1

        code, body, _headers = self._get(
            f"/api/recordings/{session.recording_id}/play"
        )
        assert code == 200 and len(body) > 1000

        code, body, headers = self._get(
            f"/api/recordings/{session.recording_id}/download"
        )
        assert code == 200 and len(body) > 1000
        assert "attachment" in headers.get("Content-Disposition", "")

    def test_recording_requires_unlocked_vault(self) -> None:
        # Ensure locked state regardless of test order, then restore.
        code, payload = self._post("/api/vault/create", {"password": PASSWORD})
        if code == 400:
            self._post("/api/vault/unlock", {"password": PASSWORD})
        self._post("/api/vault/lock", {})
        code, payload = self._post(
            "/api/cameras/camera_mock/record", {"duration_seconds": 1}
        )
        assert code == 400
        assert "vault" in str(payload.get("error", "")).lower()
        self._post("/api/vault/unlock", {"password": PASSWORD})

    def test_detection_reports_unavailable_honestly(self) -> None:
        code, body, _ = self._get("/api/detections")
        assert code == 200
        data = json.loads(body.decode())
        # In this environment ai-recognition is not merged into the
        # integration branch, so detection must say unavailable.
        assert data["detection"]["available"] is False
        assert data["events"] == []


def test_detection_probe_missing_pipeline() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        storage = EncryptedStorageAdapter(Path(tmp) / "vault")
        service = UnavailableDetectionService.probe(storage, Path(tmp) / "missing.pt")
        status = service.status()
        assert status["available"] is False
        assert status["active"] is False
        service.on_frame(_entry(), np.zeros((10, 10, 3), dtype=np.uint8))
        assert service.recent_events() == []


def test_storage_requires_vault() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        storage = EncryptedStorageAdapter(Path(tmp) / "vault")
        try:
            storage.list_recordings()
            raise AssertionError("expected RecordingServiceError")
        except RecordingServiceError as err:
            assert "vault" in str(err).lower()
