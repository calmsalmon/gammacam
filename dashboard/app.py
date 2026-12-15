"""Localhost dashboard over the unified security system.

Safety properties:
- Binds **127.0.0.1 only** (enforced by the CLI entry point).
- The vault password is taken from the environment/prompt at
  startup and is **never** accepted over HTTP.
- Live preview and playback stream frames in memory (JPEG per
  frame); no plaintext video file is created.  Downloads are the
  one explicit exception: an owner-requested export file, deleted
  from the server temp dir immediately after sending.
- Simulated cameras are badged ``SIMULATED`` in the API/UI and get
  an on-frame overlay, so mock footage can never be mistaken for
  genuine security footage.
- All lookups are by recording/camera id only — no user-supplied
  filesystem paths reach the server (no traversal surface).
"""

from __future__ import annotations

import logging
import tempfile
import threading
import time
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_file

from security.video_export import ExportStatus, export_recording
from storage.models import SearchFilters
from unified.system import SecuritySystem

__all__ = ["create_app"]

logger = logging.getLogger(__name__)

_INDEX_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>NeoDev Security Dashboard</title>
<style>
body{font-family:Arial,sans-serif;background:#0f172a;color:#f8fafc;margin:0}
header{background:#1e293b;padding:16px 24px} main{padding:24px;max-width:1100px;margin:auto}
.card{background:#1e293b;border-radius:16px;padding:20px;margin-bottom:20px}
.badge-sim{background:#b45309;color:#fff;padding:2px 8px;border-radius:8px;font-size:12px}
.badge-live{background:#166534;color:#fff;padding:2px 8px;border-radius:8px;font-size:12px}
table{width:100%} td,th{padding:6px;text-align:left}
img.preview{max-width:100%;border-radius:10px}
</style></head><body>
<header><h1>NeoDev Security Dashboard</h1><span>Local mode (127.0.0.1)</span></header>
<main>
<h2>Cameras</h2><div id="cameras">loading…</div>
<h2>Recordings</h2>
<input id="q" placeholder="search: id, camera_0, person…">
<button onclick="loadRecordings()">Search</button>
<div id="recordings"></div>
<p style="color:#94a3b8">Downloads are plaintext files you requested;
they leave vault protection. Simulated cameras are labeled and their
frames are watermarked SIMULATED.</p>
</main>
<script>
async function loadCameras(){
  const r = await fetch('/api/cameras'); const data = await r.json();
  document.getElementById('cameras').innerHTML = data.map(c =>
    `<div class="card"><h3>${c.camera_id} (${c.device_key})
    ${c.simulated ? '<span class="badge-sim">SIMULATED — demonstration footage</span>' : '<span class="badge-live">LIVE</span>'}</h3>
    <img class="preview" src="/preview/${c.camera_id}"><div>${c.state}</div></div>`
  ).join('') || '<p>No cameras registered.</p>';
}
async function loadRecordings(){
  const q = document.getElementById('q').value;
  const r = await fetch('/api/recordings?q=' + encodeURIComponent(q));
  const data = await r.json();
  document.getElementById('recordings').innerHTML = '<table><tr><th>id</th><th>camera</th><th>time</th><th>size</th><th></th><th></th></tr>' +
   data.map(r => `<tr><td>${r.recording_id.slice(0,12)}</td><td>${r.camera_id||'upload'}</td><td>${r.timestamp}</td><td>${r.file_size}</td>
   <td><a href="/play/${r.recording_id}" target="_blank">Play</a></td>
   <td><a href="/download/${r.recording_id}">Download</a></td></tr>`).join('') + '</table>';
}
loadCameras(); loadRecordings();
</script></body></html>"""


def create_app(
    system: SecuritySystem,
    transport_kind: str = "simulated",
) -> Flask:
    """Build the dashboard Flask app around a unified system.

    Args:
        system: Unlocked SecuritySystem facade.
        transport_kind: ``simulated`` or ``usb`` for live preview.

    Returns:
        Flask: Configured application (not yet serving).
    """
    app = Flask(__name__)
    app.config["SYSTEM"] = system
    app.config["TRANSPORT_KIND"] = transport_kind

    @app.get("/")
    def index() -> Response:
        return Response(_INDEX_HTML, mimetype="text/html")

    @app.get("/api/cameras")
    def api_cameras() -> Response:
        payload = []
        for descriptor in system.registry.all_cameras():
            simulated = descriptor.transport.value == "simulated"
            payload.append(
                {
                    "camera_id": descriptor.camera_id,
                    "device_key": descriptor.device_key,
                    "name": descriptor.name,
                    "transport": descriptor.transport.value,
                    "simulated": simulated,
                    "state": "registered",
                }
            )
        return jsonify(payload)

    @app.get("/api/recordings")
    def api_recordings() -> Response:
        query = request.args.get("q", "").strip()
        filters = SearchFilters()
        if query:
            lowered = query.lower()
            if lowered.startswith("camera"):
                filters = SearchFilters(camera_id=lowered.replace(" ", "_"))
            elif lowered in {"person", "vehicle", "car", "truck"}:
                filters = SearchFilters(tags=(f"{lowered}_detected",))
            else:
                filters = SearchFilters(recording_id_contains=query)
        result = system.search(filters, page_size=200)
        return jsonify(
            [
                {
                    "recording_id": r.recording_id,
                    "camera_id": r.camera_id,
                    "timestamp": r.timestamp,
                    "duration_seconds": r.duration_seconds,
                    "file_size": r.file_size,
                    "tags": list(r.tags),
                }
                for r in result.items
            ]
        )

    @app.get("/api/events")
    def api_events() -> Response:
        rows = system.search_detections(
            class_name=request.args.get("class", ""),
            camera_id=request.args.get("camera", ""),
            kind="event",
        )
        return jsonify(
            [
                {
                    "recording_id": r["recording_id"],
                    "camera_id": r["camera_id"],
                    "event_type": r["class_name"],
                    "confidence": r["confidence"],
                    "frame_index": r["frame_index"],
                }
                for r in rows[:500]
            ]
        )

    @app.get("/api/health")
    def api_health() -> Response:
        health = system.health()
        return jsonify(
            {
                "vault_unlocked": health.vault_unlocked,
                "recordings_indexed": health.recordings_indexed,
                "detections_stored": health.detections_stored,
                "cameras_registered": health.cameras_registered,
                "ffmpeg_available": health.ffmpeg_available,
                "models_available": health.models_available,
                "notes": list(health.notes),
            }
        )

    @app.get("/preview/<camera_id>")
    def preview(camera_id: str) -> Response:
        if camera_id not in system.registry:
            return jsonify({"error": "unknown camera"}), 404
        simulated = (
            system.registry.get(camera_id).transport.value == "simulated"
        )
        return Response(
            _preview_stream(system, camera_id, simulated),
            mimetype="multipart/x-mixed-replace; boundary=frame",
        )

    @app.get("/play/<recording_id>")
    def play(recording_id: str) -> Response:
        try:
            record = system.database.get_recording(recording_id)
        except Exception:  # noqa: BLE001 - id lookup failure is a 404
            record = None
        if record is None:
            return jsonify({"error": "recording not found"}), 404
        return Response(
            _playback_stream(system, record.recording_id),
            mimetype="multipart/x-mixed-replace; boundary=frame",
        )

    @app.get("/download/<recording_id>")
    def download(recording_id: str) -> Response:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "export.mkv"
            result = export_recording(
                system.vault, recording_id, target, overwrite=True
            )
            if result.status is not ExportStatus.SUCCESS:
                return jsonify({"error": result.error}), 404
            assert result.destination is not None
            data = result.destination.read_bytes()
            filename = f"{result.recording_id[:12]}{result.destination.suffix}"
            return Response(
                data,
                mimetype="video/x-matroska"
                if result.container == "mkv"
                else "video/mp4",
                headers={
                    "Content-Disposition": f'attachment; filename="{filename}"',
                    "X-Export-Warning": "plaintext-unprotected",
                },
            )

    return app


def _jpeg_frame(frame: object, simulated: bool) -> bytes:
    """Encode one frame as JPEG (watermarked when simulated).

    Args:
        frame: Image array from a decoder/capture.
        simulated: Whether to stamp the SIMULATED overlay.

    Returns:
        bytes: JPEG bytes (empty when encoding unavailable).
    """
    try:
        import cv2
    except ImportError:
        return b""
    if simulated:
        try:
            cv2.putText(
                frame, "SIMULATED - NOT SECURITY FOOTAGE",  # type: ignore[arg-type]
                (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                (0, 0, 255), 2,
            )
        except Exception:  # noqa: BLE001 - overlay best-effort
            pass
    if isinstance(frame, (bytes, bytearray, memoryview)):
        return b""
    try:
        ok, buffer = cv2.imencode(".jpg", frame)  # type: ignore[arg-type]
    except cv2.error:
        return b""
    return buffer.tobytes() if ok else b""


def _multipart(jpeg: bytes) -> bytes:
    """Wrap one JPEG as an MJPEG multipart chunk.

    Args:
        jpeg: JPEG bytes.

    Returns:
        bytes: Multipart chunk.
    """
    return (
        b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
    )


def _preview_stream(
    system: SecuritySystem, camera_id: str, simulated: bool
) -> object:
    """Yield MJPEG preview frames for one camera (in memory only).

    Simulated cameras render synthetic frames; USB cameras capture
    via the existing CameraManager.  Ends after a bounded number of
    frames per request to keep HTTP handlers finite in tests; a
    browser reconnects continuously.

    Args:
        system: Unified facade.
        camera_id: Camera identifier.
        simulated: Whether the source is simulated.

    Yields:
        bytes: MJPEG chunks.
    """
    if simulated:
        from multicam.transport import SimulatedTransport, _synthetic_frame

        import numpy as np

        transport = SimulatedTransport(width=320, height=240, fps=10.0)
        seed = sum(camera_id.encode()) % 256
        for index in range(60):
            raw = _synthetic_frame(320, 240, seed, index)
            frame = np.frombuffer(raw, dtype=np.uint8).reshape(240, 320, 3)
            jpeg = _jpeg_frame(frame.copy(), simulated=True)
            if jpeg:
                yield _multipart(jpeg)
            time.sleep(0.05)
        return
    # USB path: capture frames via the existing camera manager.
    from camera.camera_manager import CameraManager
    from camera.config import CameraConfig

    descriptor = system.registry.get(camera_id)
    index = int("".join(c for c in descriptor.device_key if c.isdigit()) or 0)
    manager = CameraManager(CameraConfig(camera_index=index))
    try:
        manager.open()
        for _ in range(120):
            frame = manager.try_read_frame()
            if frame is None:
                time.sleep(0.03)
                continue
            jpeg = _jpeg_frame(frame, simulated=False)
            if jpeg:
                yield _multipart(jpeg)
    except Exception:  # noqa: BLE001 - preview ends cleanly on error
        logger.debug("USB preview ended for %s", camera_id, exc_info=True)
    finally:
        manager.close()


def _playback_stream(system: SecuritySystem, recording_id: str) -> object:
    """Yield MJPEG frames by progressively decrypting a recording.

    Authentication is per-chunk (decrypt_iter): unauthenticated
    bytes never reach the decoder, and the completion marker is
    verified at end-of-stream.

    Args:
        system: Unified facade.
        recording_id: Full recording id.

    Yields:
        bytes: MJPEG chunks.
    """
    from storage.playback_manager import PlaybackManager

    frames: list[object] = []
    done = threading.Event()

    def _collect(frame: object) -> None:
        frames.append(frame)

    def _run() -> None:
        try:
            player = PlaybackManager(system.vault, system.database, frame_sink=_collect)
            player.play(recording_id)
            player.wait(timeout=120.0)
        finally:
            done.set()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    sent = 0
    while not done.is_set() or sent < len(frames):
        while sent < len(frames):
            jpeg = _jpeg_frame(frames[sent], simulated=False)
            sent += 1
            if jpeg:
                yield _multipart(jpeg)
        if not done.is_set():
            time.sleep(0.05)
