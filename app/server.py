"""Offline-first local HTTP server (Python standard library only).

Binds to loopback by default, serves the bundled dashboard, JSON
APIs, MJPEG live preview, and validated recording playback/download.
No CDN scripts/styles/fonts, no cloud database, no external auth:
everything essential is loaded from local files so the application
starts and runs with no internet and no Wi-Fi.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import re
import shutil
import threading
import urllib.parse
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.adapters.detection_adapter import EventDetectionService
from app.adapters.storage_adapter import (
    EncryptedStorageAdapter,
    RecordingServiceError,
    VaultNotConfiguredError,
)
from app.config import AppConfig, load_cameras, save_cameras
from app.connectivity import ConnectivityMonitor
from app.health import collect_health
from app.live_stream import LiveStreamService, StreamLimitError
from app.models import CameraConfigEntry, ConnectionKind
from app.recording_service import RecordingService

logger = logging.getLogger(__name__)

__all__ = ["SecurityApplication", "create_server", "main"]

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
_MAX_BODY_BYTES = 1_000_000


class SecurityApplication:
    """Wires adapters/services together and serves the local UI.

    Args:
        config: Local application configuration.
    """

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        config.data_dir.mkdir(parents=True, exist_ok=True)
        self.storage = EncryptedStorageAdapter(config.vault_dir)
        self.connectivity = ConnectivityMonitor(force_offline=config.force_offline)

        from app.adapters.detection_adapter import UnavailableDetectionService

        model_path = config.data_dir.parent / "models" / "yolo26n.pt"
        self.detection: EventDetectionService = UnavailableDetectionService.probe(
            self.storage, model_path
        )
        cameras = load_cameras(config.cameras_path)
        self.live = LiveStreamService(
            cameras,
            max_streams=config.max_live_streams,
            frame_hook=self.detection.on_frame,
        )
        self.recording = RecordingService(self.storage, config.data_dir)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # -- Lifecycle -----------------------------------------------------------------

    def start(self) -> None:
        """Bind the local server and serve in a background thread."""
        server = ThreadingHTTPServer(
            (self.config.host, self.config.port), _make_handler(self)
        )
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever, daemon=True, name="neodev-http"
        )
        self._thread.start()
        logger.info(
            "NeoDev local UI at http://%s:%d (offline-capable)",
            self.config.host, self.config.port,
        )

    def stop(self) -> None:
        """Stop live streams and the HTTP server."""
        self.live.close_all()
        try:
            self.detection.stop()
        except Exception:  # noqa: BLE001 - shutdown must not mask errors
            pass
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    @property
    def address(self) -> tuple[str, int]:
        """Return the bound (host, port)."""
        if self._server is None:
            return self.config.host, self.config.port
        host, port = self._server.server_address[:2]
        return str(host), int(port)

    # -- Domain operations used by handlers -----------------------------------------

    def live_snapshots(self) -> list[dict[str, object]]:
        """Return per-camera live status including connection kind."""
        result: list[dict[str, object]] = []
        for entry in self.live.cameras():
            snap = self.live.snapshot(entry.camera_id)
            result.append(
                {
                    **asdict(snap),
                    "name": entry.name,
                    "kind": str(entry.kind),
                    "connection_label": entry.connection_label,
                    "group": entry.group,
                    "enabled": entry.enabled,
                    "device_index": entry.device_index,
                    "width": entry.width,
                    "height": entry.height,
                    "fps": entry.fps,
                }
            )
        return result

    def upsert_camera(self, payload: dict[str, object]) -> dict[str, object]:
        """Create or update one camera definition and persist it."""
        camera_id = str(payload.get("camera_id") or "").strip()
        if not camera_id:
            raise RecordingServiceError("camera_id is required")
        cameras = self.live.cameras()
        existing = next((c for c in cameras if c.camera_id == camera_id), None)
        entry = CameraConfigEntry(
            camera_id=camera_id,
            name=str(payload.get("name") or camera_id),
            kind=ConnectionKind(str(payload.get("kind") or "usb")),
            device_index=int(payload.get("device_index", existing.device_index if existing else 0)),
            source_url=str(payload.get("source_url") or (existing.source_url if existing else "")),
            bridge_host=str(payload.get("bridge_host") or (existing.bridge_host if existing else "")),
            bridge_port=int(payload.get("bridge_port") or (existing.bridge_port if existing else 0)),
            group=str(payload.get("group") or (existing.group if existing else "")),
            width=int(payload.get("width") or (existing.width if existing else 1280)),
            height=int(payload.get("height") or (existing.height if existing else 720)),
            fps=float(payload.get("fps") or (existing.fps if existing else 30.0)),
            enabled=bool(payload.get("enabled", existing.enabled if existing else True)),
        )
        updated = [entry if c.camera_id == camera_id else c for c in cameras]
        if existing is None:
            updated.append(entry)
        save_cameras(self.config.cameras_path, updated)
        self.live.set_cameras(updated)
        return {"camera_id": camera_id, "saved": True}

    def delete_camera(self, camera_id: str) -> dict[str, object]:
        """Remove one camera definition and persist the change."""
        cameras = [c for c in self.live.cameras() if c.camera_id != camera_id]
        save_cameras(self.config.cameras_path, cameras)
        self.live.set_cameras(cameras)
        return {"camera_id": camera_id, "deleted": True}


def create_server(config: AppConfig) -> SecurityApplication:
    """Create (but do not start) the local application server."""
    return SecurityApplication(config)


def main() -> None:
    """Console entry point: ``python -m app.server``."""
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="NeoDev 2026 local security UI (offline)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--offline", action="store_true", help="Force offline mode reporting")
    args = parser.parse_args()

    from app.config import default_data_dir

    config = AppConfig(
        data_dir=Path(args.data_dir) if args.data_dir else default_data_dir(),
        host=args.host,
        port=args.port,
        force_offline=args.offline,
    )
    app = create_server(config)
    app.start()
    host, port = app.address
    print(f"NeoDev 2026 local security UI: http://{host}:{port}")
    print("No internet, Wi-Fi, account, or subscription required for local features.")
    print("Press Ctrl+C to stop.")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        app.stop()


# ---------------------------------------------------------------------------
# HTTP handling
# ---------------------------------------------------------------------------


def _make_handler(app: SecurityApplication) -> type[BaseHTTPRequestHandler]:
    """Build a request handler bound to one application instance."""

    class Handler(BaseHTTPRequestHandler):
        """Local-only request handler (loopback by default)."""

        server_version = "NeoDevLocal/0.1"

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            logger.debug("%s - %s", self.address_string(), format % args)

        # -- helpers -------------------------------------------------------

        def _send_json(self, payload: object, status: int = 200) -> None:
            """Send a JSON response."""
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_error_json(self, message: str, status: int) -> None:
            """Send a JSON error response."""
            self._send_json({"error": message}, status=status)

        def _read_json(self) -> dict[str, object]:
            """Read and parse a bounded JSON request body."""
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > _MAX_BODY_BYTES:
                raise RecordingServiceError("Invalid request body size")
            raw = self.rfile.read(length)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise RecordingServiceError("JSON object expected")
            return parsed

        def _serve_file(self, path: Path, content_type: str) -> None:
            """Serve one bundled local file."""
            if not path.exists() or not path.is_file():
                self._send_error_json("Not found", 404)
                return
            data = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        # -- routing ---------------------------------------------------------

        def do_GET(self) -> None:  # noqa: N802 - stdlib naming
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            try:
                if path in ("/", "/index.html"):
                    self._serve_file(_TEMPLATES_DIR / "index.html", "text/html; charset=utf-8")
                elif path.startswith("/static/"):
                    self._serve_static(path[len("/static/") :])
                elif path == "/api/status":
                    self._status()
                elif path == "/api/connectivity":
                    self._send_json(app.connectivity.snapshot())
                elif path == "/api/cameras":
                    self._send_json({"cameras": app.live_snapshots()})
                elif path == "/api/health":
                    self._send_json(self._health_dict())
                elif path == "/api/vault/status":
                    self._send_json(app.storage.status())
                elif path == "/api/recordings":
                    self._send_json({"recordings": app.storage.list_recordings()})
                elif path == "/api/recordings/search":
                    self._search(query)
                elif path == "/api/recordings/sessions":
                    self._send_json(
                        {"sessions": [asdict(s) for s in app.recording.sessions()]}
                    )
                elif path == "/api/detections":
                    self._send_json(
                        {
                            "detection": app.detection.status(),
                            "events": app.detection.recent_events(),
                            "errors": app.storage.detection_errors(),
                        }
                    )
                elif (m := re.fullmatch(r"/api/cameras/([^/]+)/stream", path)) is not None:
                    self._mjpeg(urllib.parse.unquote(m.group(1)))
                elif (m := re.fullmatch(r"/api/cameras/([^/]+)/snapshot\.jpg", path)) is not None:
                    self._snapshot_jpg(urllib.parse.unquote(m.group(1)))
                elif (m := re.fullmatch(r"/api/cameras/([^/]+)/preview\.jpg", path)) is not None:
                    self._snapshot_jpg(urllib.parse.unquote(m.group(1)))
                elif (m := re.fullmatch(r"/api/recordings/([^/]+)/play", path)) is not None:
                    self._play(urllib.parse.unquote(m.group(1)))
                elif (m := re.fullmatch(r"/api/recordings/([^/]+)/download", path)) is not None:
                    self._download(urllib.parse.unquote(m.group(1)))
                else:
                    self._send_error_json("Not found", 404)
            except RecordingServiceError as err:
                self._send_error_json(str(err), 400)
            except VaultNotConfiguredError as err:
                self._send_error_json(str(err), 400)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as err:  # noqa: BLE001 - local API boundary
                logger.exception("Request failed")
                self._send_error_json(f"Internal error: {err}", 500)

        def do_POST(self) -> None:  # noqa: N802 - stdlib naming
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                if path == "/api/vault/create":
                    payload = self._read_json()
                    password = str(payload.get("password") or "")
                    result = app.storage.create_vault(
                        password,
                        enable_recovery=bool(payload.get("enable_recovery", False)),
                    )
                    self._send_json(result)
                elif path == "/api/vault/unlock":
                    payload = self._read_json()
                    app.storage.unlock(str(payload.get("password") or ""))
                    self._send_json({"unlocked": True})
                elif path == "/api/vault/lock":
                    app.storage.lock()
                    self._send_json({"unlocked": False})
                elif path == "/api/cameras":
                    self._send_json(app.upsert_camera(self._read_json()))
                elif (m := re.fullmatch(r"/api/cameras/([^/]+)/(start|stop)", path)) is not None:
                    camera_id = urllib.parse.unquote(m.group(1))
                    if m.group(2) == "start":
                        snap = app.live.open_stream(camera_id)
                    else:
                        snap = app.live.close_stream(camera_id)
                    self._send_json(asdict(snap))
                elif (m := re.fullmatch(r"/api/cameras/([^/]+)", path)) is not None:
                    self._send_json(app.delete_camera(urllib.parse.unquote(m.group(1))))
                elif (m := re.fullmatch(r"/api/cameras/([^/]+)/record", path)) is not None:
                    camera_id = urllib.parse.unquote(m.group(1))
                    payload = self._read_json()
                    duration = float(payload.get("duration_seconds") or app.config.default_recording_seconds)
                    entry = app.live.camera(camera_id)
                    busy = app.live.snapshot(camera_id).status not in (
                        "stopped",
                    )
                    session = app.recording.start_recording(
                        entry, duration, live_preview_active=busy
                    )
                    self._send_json(asdict(session), status=202)
                else:
                    self._send_error_json("Not found", 404)
            except RecordingServiceError as err:
                self._send_error_json(str(err), 400)
            except VaultNotConfiguredError as err:
                self._send_error_json(str(err), 400)
            except (StreamLimitError, KeyError, ValueError) as err:
                self._send_error_json(str(err), 400)
            except Exception as err:  # noqa: BLE001 - local API boundary
                logger.exception("Request failed")
                self._send_error_json(f"Internal error: {err}", 500)

        def do_DELETE(self) -> None:  # noqa: N802 - stdlib naming
            parsed = urllib.parse.urlparse(self.path)
            m = re.fullmatch(r"/api/cameras/([^/]+)", parsed.path)
            if m is None:
                self._send_error_json("Not found", 404)
                return
            try:
                self._send_json(app.delete_camera(urllib.parse.unquote(m.group(1))))
            except Exception as err:  # noqa: BLE001
                self._send_error_json(str(err), 400)

        # -- endpoints -------------------------------------------------------

        def _serve_static(self, relative: str) -> None:
            """Serve a bundled static asset (path-traversal safe)."""
            target = (_STATIC_DIR / relative).resolve()
            if _STATIC_DIR.resolve() not in target.parents and target != _STATIC_DIR.resolve():
                self._send_error_json("Not found", 404)
                return
            content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            self._serve_file(target, content_type)

        def _status(self) -> None:
            """Return the aggregate dashboard status."""
            self._send_json(
                {
                    "application": "NeoDev 2026 local security",
                    "connectivity": app.connectivity.snapshot(),
                    "vault": app.storage.status(),
                    "detection": app.detection.status(),
                    "cameras": app.live_snapshots(),
                    "health": self._health_dict(),
                }
            )

        def _health_dict(self) -> dict[str, object]:
            """Return aggregated health as a dict."""
            report = collect_health(
                app.storage,
                app.live,
                app.connectivity,
                app.config.data_dir,
                detection_status=app.detection.status(),
            )
            return asdict(report)

        def _search(self, query: dict[str, list[str]]) -> None:
            """Search recordings in the local index."""
            text = (query.get("q") or [""])[0]
            camera_id = (query.get("camera_id") or [""])[0]
            page = int((query.get("page") or ["1"])[0])
            page_size = int((query.get("page_size") or ["50"])[0])
            self._send_json(
                app.storage.search_recordings(text, camera_id, page, page_size)
            )

        def _mjpeg(self, camera_id: str) -> None:
            """Stream live MJPEG frames for one started camera."""
            buffer = app.live.buffer_for(camera_id)
            if buffer is None:
                # Auto-start on first view: only this stream activates.
                try:
                    app.live.open_stream(camera_id)
                except Exception as err:  # noqa: BLE001 - surfaced below
                    self._send_error_json(str(err), 400)
                    return
                buffer = app.live.buffer_for(camera_id)
            assert buffer is not None
            self.send_response(200)
            self.send_header(
                "Content-Type", "multipart/x-mixed-replace; boundary=frame"
            )
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            sequence = 0
            try:
                while True:
                    item = buffer.wait_next(sequence, timeout=10.0)
                    if item is None:
                        snap = app.live.snapshot(camera_id)
                        if str(snap.status) in {"disconnected", "error", "stopped"}:
                            placeholder = _error_frame(snap.status, snap.last_error)
                            self.wfile.write(_mjpeg_part(placeholder))
                            return
                        continue
                    jpeg, sequence, _captured = item
                    self.wfile.write(_mjpeg_part(jpeg))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _snapshot_jpg(self, camera_id: str) -> None:
            """Return the latest JPEG frame (or 503 if none yet)."""
            buffer = app.live.buffer_for(camera_id)
            item = buffer.latest() if buffer is not None else None
            if item is None:
                self._send_error_json(
                    "No frame yet; start the camera stream first", 503
                )
                return
            jpeg, _seq, _at = item
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpeg)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(jpeg)

        def _play(self, recording_id: str) -> None:
            """Stream a decrypted recording (temp file, deleted after)."""
            tmp_path = app.storage.decrypt_to_temp(recording_id)
            try:
                data = tmp_path.read_bytes()
            finally:
                shutil.rmtree(tmp_path.parent, ignore_errors=True)
            content_type = mimetypes.guess_type(tmp_path.name)[0] or "video/x-matroska"
            if recording_id:
                pass
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _download(self, recording_id: str) -> None:
            """Download a validated decrypted copy of one recording."""
            exported = app.storage.export_recording_file(
                recording_id, app.config.exports_dir
            )
            try:
                data = exported.read_bytes()
            finally:
                exported.unlink(missing_ok=True)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{exported.name}"',
            )
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def _mjpeg_part(jpeg: bytes) -> bytes:
    """Wrap one JPEG as an MJPEG multipart chunk."""
    return (
        b"--frame\r\n"
        b"Content-Type: image/jpeg\r\n"
        b"Content-Length: " + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n"
    )


def _error_frame(status: object, error: str) -> bytes:
    """Build a small JPEG explaining a stopped/disconnected stream."""
    import numpy as np

    frame = np.zeros((360, 640, 3), dtype=np.uint8)
    frame[:] = (40, 40, 40)
    try:
        import cv2

        cv2.putText(
            frame,
            f"Camera {status}",
            (30, 80),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.0,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
        message = (error or "No stream")[:90]
        cv2.putText(
            frame,
            message,
            (30, 140),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (180, 180, 255),
            1,
            cv2.LINE_AA,
        )
        from app.frames import encode_jpeg

        return encode_jpeg(frame, quality=70)
    except Exception:  # noqa: BLE001 - fallback is a 1px JPEG via caller retry
        import cv2

        ok, encoded = cv2.imencode(".jpg", frame)
        return encoded.tobytes() if ok else b""


if __name__ == "__main__":
    main()
