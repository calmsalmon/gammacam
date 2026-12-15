"""System health aggregation for the dashboard."""

from __future__ import annotations

import platform
import shutil
import sys
from pathlib import Path

from app.adapters.storage_adapter import EncryptedStorageAdapter
from app.connectivity import ConnectivityMonitor
from app.live_stream import LiveStreamService
from app.models import HealthReport

__all__ = ["collect_health"]


def collect_health(
    storage: EncryptedStorageAdapter,
    live: LiveStreamService,
    connectivity: ConnectivityMonitor,
    data_dir: Path,
    detection_status: dict[str, object] | None = None,
) -> HealthReport:
    """Aggregate application/camera/storage/encryption health.

    Every field reflects a real probe or service state; nothing is
    reported healthy unless the underlying service actually is.
    (Recording during a total power outage is impossible without
    backup power — the UI never claims otherwise.)
    """
    vault_status = storage.status()
    snapshots = live.snapshots()
    connected = sum(
        1 for snap in snapshots if str(snap.status) in {"live", "starting", "reconnecting"}
    )
    details: list[str] = []
    details.append(f"Python {sys.version.split()[0]} on {platform.system()}")
    details.append(f"Connectivity: {connectivity.snapshot()['state']}")
    if storage.detection_errors():
        details.append(f"Detection errors: {storage.detection_errors()[-1]}")

    detection = "unavailable"
    if detection_status is not None:
        if detection_status.get("active"):
            detection = "active (local model)"
        elif detection_status.get("available"):
            detection = "available (local model loaded)"
        else:
            detection = "unavailable"

    recording = "available (vault unlocked)" if storage.is_unlocked else "unavailable (vault locked)"
    encryption = str(vault_status.get("encryption", "unavailable"))
    storage_state = str(vault_status.get("storage", "unavailable"))
    free_bytes = int(vault_status.get("storage_free_bytes", 0) or 0)
    if free_bytes == 0:
        try:
            free_bytes = int(shutil.disk_usage(data_dir).free)
        except OSError:
            free_bytes = 0

    errors = [
        f"{snap.camera_id}: {snap.last_error}"
        for snap in snapshots
        if snap.last_error and str(snap.status) in {"error", "disconnected"}
    ]
    details.extend(errors[:5])

    return HealthReport(
        application="running",
        vault="unlocked" if storage.is_unlocked else ("created (locked)" if vault_status.get("vault_exists") else "not created"),
        encryption=encryption,
        storage=storage_state,
        recording_service=recording,
        cameras_connected=connected,
        cameras_total=len(snapshots),
        detection=detection,
        last_successful_recording_at=str(vault_status.get("last_successful_recording_at", "")),
        storage_free_bytes=free_bytes,
        details=tuple(details),
    )
