"""Shared data models for the local security application."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path


class ConnectionKind(StrEnum):
    """How a camera reaches this computer."""

    USB = "usb"
    ETHERNET_IP = "ethernet_ip"
    BLUETOOTH_BRIDGE = "bluetooth_bridge"
    MOCK = "mock"


class StreamStatus(StrEnum):
    """Live stream lifecycle state."""

    STOPPED = "stopped"
    STARTING = "starting"
    LIVE = "live"
    RECONNECTING = "reconnecting"
    DISCONNECTED = "disconnected"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class CameraConfigEntry:
    """One persisted camera definition.

    Attributes:
        camera_id: Stable application identifier (``camera_1``...).
        name: Human-readable label shown in the UI.
        kind: Connection kind for this camera.
        device_index: USB/OpenCV device index (USB kind).
        source_url: RTSP/MJPEG URL (Ethernet/IP kind). Stored only
            locally; never logged in full by the UI layer.
        bridge_host: Bluetooth-bridge TCP host (bridge kind).
        bridge_port: Bluetooth-bridge TCP port (bridge kind).
        group: Optional user grouping label.
        width: Requested frame width.
        height: Requested frame height.
        fps: Requested/nominal frame rate.
        enabled: Whether the camera may be started.
    """

    camera_id: str
    name: str
    kind: ConnectionKind
    device_index: int = 0
    source_url: str = ""
    bridge_host: str = ""
    bridge_port: int = 0
    group: str = ""
    width: int = 1280
    height: int = 720
    fps: float = 30.0
    enabled: bool = True

    @property
    def is_mock(self) -> bool:
        """Return True for demonstration cameras (never real hardware)."""
        return self.kind is ConnectionKind.MOCK

    @property
    def connection_label(self) -> str:
        """Return the short connection-type label for display."""
        labels = {
            ConnectionKind.USB: "USB",
            ConnectionKind.ETHERNET_IP: "Ethernet / IP",
            ConnectionKind.BLUETOOTH_BRIDGE: "Bluetooth bridge (Ethernet)",
            ConnectionKind.MOCK: "Mock (demo)",
        }
        return labels[self.kind]


@dataclass(slots=True)
class CameraRuntimeState:
    """Mutable runtime state for one camera (not persisted)."""

    camera_id: str
    connected: bool = False
    last_frame_at: str = ""
    last_error: str = ""
    frames_received: int = 0
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class StreamSnapshot:
    """Point-in-time live-stream status for one camera."""

    camera_id: str
    status: StreamStatus
    is_mock: bool
    has_frame: bool = False
    frames_sent: int = 0
    reconnect_attempts: int = 0
    last_frame_at: str = ""
    last_error: str = ""
    started_at: str = ""


@dataclass(frozen=True, slots=True)
class RecordingSession:
    """State of one recording operation."""

    session_id: str
    camera_id: str
    status: str  # running | success | failure
    started_at: str
    finished_at: str = ""
    duration_seconds: float = 0.0
    recording_id: str = ""
    error: str = ""
    file_size_bytes: int = 0


@dataclass(frozen=True, slots=True)
class DetectionRecord:
    """One locally produced detection event (never fabricated here)."""

    camera_id: str
    kind: str
    timestamp: str
    detail: str = ""
    recording_id: str = ""


@dataclass(frozen=True, slots=True)
class HealthReport:
    """Aggregated local-system health for the dashboard."""

    application: str
    vault: str
    encryption: str
    storage: str
    recording_service: str
    cameras_connected: int
    cameras_total: int
    detection: str
    last_successful_recording_at: str = ""
    storage_free_bytes: int = 0
    details: tuple[str, ...] = ()
