"""Camera registry: persistent identities and lifecycle bookkeeping.

Identities are assigned from the stable physical ``device_key``
(USB path/index, bridge address, simulator name).  The registry is
persisted as JSON inside the vault (``cameras.json``) so a camera
keeps its id (``camera_0`` …) across restarts and reconnects.
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from multicam.exceptions import CameraNotRegisteredError, DuplicateCameraError
from multicam.models import (
    CameraCapabilities,
    CameraDescriptor,
    TransportKind,
)

__all__ = ["CameraRegistry"]

logger = logging.getLogger(__name__)


class CameraRegistry:
    """Thread-safe registry of known cameras.

    Args:
        registry_path: JSON file persisting registrations.  ``None``
            keeps the registry in-memory only (tests).
    """

    def __init__(self, registry_path: Path | None = None) -> None:
        self._path = Path(registry_path) if registry_path else None
        self._lock = threading.RLock()
        self._by_key: dict[str, CameraDescriptor] = {}
        self._by_id: dict[str, CameraDescriptor] = {}
        self._next_index = 0
        self._load()

    # -- Registration ---------------------------------------------------------------

    def register(
        self,
        device_key: str,
        name: str = "",
        transport: TransportKind = TransportKind.USB,
        capabilities: CameraCapabilities | None = None,
    ) -> CameraDescriptor:
        """Register a camera, or return its existing descriptor.

        Idempotent by ``device_key``: re-registering the same physical
        device returns the original descriptor (identity persists).

        Args:
            device_key: Stable physical identity string.
            name: Human-readable label.
            transport: Serving transport kind.
            capabilities: Reported capabilities.

        Returns:
            CameraDescriptor: The persistent registration.
        """
        with self._lock:
            existing = self._by_key.get(device_key)
            if existing is not None:
                return existing
            camera_id = f"camera_{self._next_index}"
            self._next_index += 1
            descriptor = CameraDescriptor(
                camera_id=camera_id,
                device_key=device_key,
                name=name or camera_id,
                transport=transport,
                capabilities=capabilities or CameraCapabilities(),
                registered_at=datetime.now(timezone.utc).isoformat(),
            )
            self._by_key[device_key] = descriptor
            self._by_id[camera_id] = descriptor
            self._save()
            logger.info(
                "Registered %s (%s, %s)", camera_id, device_key, transport
            )
            return descriptor

    def register_strict(
        self,
        device_key: str,
        name: str = "",
        transport: TransportKind = TransportKind.USB,
        capabilities: CameraCapabilities | None = None,
    ) -> CameraDescriptor:
        """Register a camera, rejecting duplicate device keys.

        Args:
            device_key: Stable physical identity string.
            name: Human-readable label.
            transport: Serving transport kind.
            capabilities: Reported capabilities.

        Returns:
            CameraDescriptor: The new registration.

        Raises:
            DuplicateCameraError: If ``device_key`` is already known.
        """
        with self._lock:
            if device_key in self._by_key:
                raise DuplicateCameraError(
                    f"Device {device_key!r} is already registered as "
                    f"{self._by_key[device_key].camera_id}"
                )
            return self.register(device_key, name, transport, capabilities)

    # -- Queries ----------------------------------------------------------------------

    def get(self, camera_id: str) -> CameraDescriptor:
        """Return a descriptor by camera id.

        Args:
            camera_id: ``camera_N`` identifier.

        Returns:
            CameraDescriptor: The registration.

        Raises:
            CameraNotRegisteredError: If unknown.
        """
        with self._lock:
            descriptor = self._by_id.get(camera_id)
            if descriptor is None:
                raise CameraNotRegisteredError(
                    f"Unknown camera {camera_id!r}; registered: "
                    f"{', '.join(sorted(self._by_id)) or '(none)'}"
                )
            return descriptor

    def get_by_key(self, device_key: str) -> CameraDescriptor | None:
        """Return a descriptor by device key, or ``None``."""
        with self._lock:
            return self._by_key.get(device_key)

    def all_cameras(self) -> list[CameraDescriptor]:
        """Return all registrations ordered by camera id number."""
        with self._lock:
            return sorted(
                self._by_id.values(),
                key=lambda d: int(d.camera_id.rsplit("_", 1)[-1]),
            )

    def __contains__(self, camera_id: object) -> bool:
        """Return True when ``camera_id`` is registered."""
        return isinstance(camera_id, str) and camera_id in self._by_id

    def __len__(self) -> int:
        """Return the number of registered cameras."""
        with self._lock:
            return len(self._by_id)

    # -- Persistence --------------------------------------------------------------------

    def _save(self) -> None:
        """Persist registrations to JSON (no-op when path is None)."""
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "next_index": self._next_index,
            "cameras": [
                {
                    "camera_id": d.camera_id,
                    "device_key": d.device_key,
                    "name": d.name,
                    "transport": d.transport.value,
                    "capabilities": {
                        "width": d.capabilities.width,
                        "height": d.capabilities.height,
                        "fps": d.capabilities.fps,
                        "transports": [
                            t.value for t in d.capabilities.transports
                        ],
                        "supports_recording": (
                            d.capabilities.supports_recording
                        ),
                    },
                    "registered_at": d.registered_at,
                }
                for d in self.all_cameras()
            ],
        }
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self._path)

    def _load(self) -> None:
        """Load persisted registrations when the file exists."""
        if self._path is None or not self._path.exists():
            return
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.exception("Corrupt camera registry; starting empty")
            return
        self._next_index = int(payload.get("next_index", 0))
        for raw in payload.get("cameras", []):
            caps_raw = raw.get("capabilities", {})
            descriptor = CameraDescriptor(
                camera_id=str(raw["camera_id"]),
                device_key=str(raw["device_key"]),
                name=str(raw.get("name", raw["camera_id"])),
                transport=TransportKind(
                    str(raw.get("transport", TransportKind.USB.value))
                ),
                capabilities=CameraCapabilities(
                    width=int(caps_raw.get("width", 1280)),
                    height=int(caps_raw.get("height", 720)),
                    fps=float(caps_raw.get("fps", 30.0)),
                    transports=tuple(
                        TransportKind(t)
                        for t in caps_raw.get(
                            "transports", [TransportKind.USB.value]
                        )
                    ),
                    supports_recording=bool(
                        caps_raw.get("supports_recording", True)
                    ),
                ),
                registered_at=str(raw.get("registered_at", "")),
            )
            self._by_key[descriptor.device_key] = descriptor
            self._by_id[descriptor.camera_id] = descriptor
        # Never reuse an index even if next_index was tampered down.
        if self._by_id:
            highest = max(
                int(cid.rsplit("_", 1)[-1]) for cid in self._by_id
            )
            self._next_index = max(self._next_index, highest + 1)


def new_device_key(prefix: str = "sim") -> str:
    """Generate a fresh unique simulated device key.

    Args:
        prefix: Key namespace (``sim``, ``bt-bridge``, ...).

    Returns:
        str: Unique device key.
    """
    return f"{prefix}-{uuid.uuid4().hex[:8]}"
