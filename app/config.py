"""Local application configuration (no account, no cloud, no network)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from app.models import CameraConfigEntry, ConnectionKind

__all__ = ["AppConfig", "default_data_dir", "load_cameras", "save_cameras"]


def default_data_dir() -> Path:
    """Return the local data directory (``NEODEV_DATA_DIR`` or ./data)."""
    override = os.environ.get("NEODEV_DATA_DIR", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent / "data"


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Runtime settings for the local application.

    Attributes:
        data_dir: Root for vault, index database, exports, config.
        host: Bind address. Loopback-only by default for safety.
        port: TCP port for the local web UI.
        force_offline: When True, report offline mode regardless of
            network probes (manual offline switch).
        max_live_streams: Hard cap on simultaneous live decoders.
        default_recording_seconds: Default clip length.
    """

    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8765
    force_offline: bool = False
    max_live_streams: int = 16
    default_recording_seconds: float = 10.0

    @property
    def vault_dir(self) -> Path:
        """Return the encrypted-vault directory."""
        return self.data_dir / "vault"

    @property
    def cameras_path(self) -> Path:
        """Return the persisted camera configuration file."""
        return self.data_dir / "cameras.json"

    @property
    def exports_dir(self) -> Path:
        """Return the directory for short-lived plaintext exports."""
        return self.data_dir / "exports"


def _seed_cameras() -> list[CameraConfigEntry]:
    """Return first-run cameras: one labelled mock + USB slot 0."""
    return [
        CameraConfigEntry(
            camera_id="camera_mock",
            name="Mock camera (demo, not real footage)",
            kind=ConnectionKind.MOCK,
            device_index=0,
            width=640,
            height=480,
            fps=15.0,
        ),
        CameraConfigEntry(
            camera_id="camera_usb0",
            name="USB camera 0 (Logitech CH2783)",
            kind=ConnectionKind.USB,
            device_index=0,
        ),
    ]


def load_cameras(path: Path) -> list[CameraConfigEntry]:
    """Load camera entries, seeding defaults on first run.

    Args:
        path: ``cameras.json`` location.

    Returns:
        list[CameraConfigEntry]: Persisted camera definitions.
    """
    if not path.exists():
        cameras = _seed_cameras()
        save_cameras(path, cameras)
        return cameras
    raw = json.loads(path.read_text(encoding="utf-8"))
    cameras: list[CameraConfigEntry] = []
    for item in raw.get("cameras", []):
        cameras.append(
            CameraConfigEntry(
                camera_id=str(item["camera_id"]),
                name=str(item.get("name") or item["camera_id"]),
                kind=ConnectionKind(str(item["kind"])),
                device_index=int(item.get("device_index", 0)),
                source_url=str(item.get("source_url", "")),
                bridge_host=str(item.get("bridge_host", "")),
                bridge_port=int(item.get("bridge_port", 0)),
                group=str(item.get("group", "")),
                width=int(item.get("width", 1280)),
                height=int(item.get("height", 720)),
                fps=float(item.get("fps", 30.0)),
                enabled=bool(item.get("enabled", True)),
            )
        )
    return cameras


def save_cameras(path: Path, cameras: list[CameraConfigEntry]) -> None:
    """Persist camera entries as local JSON.

    Args:
        path: Destination file.
        cameras: Entries to store.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "cameras": [
            {
                "camera_id": c.camera_id,
                "name": c.name,
                "kind": str(c.kind),
                "device_index": c.device_index,
                "source_url": c.source_url,
                "bridge_host": c.bridge_host,
                "bridge_port": c.bridge_port,
                "group": c.group,
                "width": c.width,
                "height": c.height,
                "fps": c.fps,
                "enabled": c.enabled,
            }
            for c in cameras
        ]
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
