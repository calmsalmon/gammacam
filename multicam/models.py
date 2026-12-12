"""Multi-camera data models: identity, registration, stream state."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

__all__ = [
    "CameraCapabilities",
    "CameraContext",
    "CameraDescriptor",
    "ConnectionState",
    "DetectionEvent",
    "RecordingSessionResult",
    "StreamHealth",
    "StreamState",
    "TransportKind",
]


class TransportKind(StrEnum):
    """How frames arrive from a camera."""

    USB = "usb"
    BLUETOOTH_BRIDGE = "bluetooth_bridge"
    SIMULATED = "simulated"


class ConnectionState(StrEnum):
    """Physical/logical connection state of one camera."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    FAILED = "failed"


class StreamState(StrEnum):
    """Streaming/recording state of one camera context."""

    IDLE = "idle"
    STREAMING = "streaming"
    RECORDING = "recording"
    STOPPED = "stopped"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class CameraCapabilities:
    """Device capabilities reported at registration/discovery.

    Attributes:
        width: Max/requested frame width.
        height: Max/requested frame height.
        fps: Nominal frame rate.
        transports: Transports the device/bridge supports.
        supports_recording: Whether timed recording is supported.
    """

    width: int = 1280
    height: int = 720
    fps: float = 30.0
    transports: tuple[TransportKind, ...] = (TransportKind.USB,)
    supports_recording: bool = True


@dataclass(frozen=True, slots=True)
class CameraDescriptor:
    """Persistent registration record for one camera.

    Attributes:
        camera_id: Stable identifier (``camera_0``, ``camera_1``, ...).
        device_key: Stable physical identity (e.g. USB index path or
            bridge address) used to re-attach the same id after
            reconnects/restarts.
        name: Human-readable label.
        transport: Transport kind serving this camera.
        capabilities: Reported capabilities.
        registered_at: ISO-8601 registration timestamp.
    """

    camera_id: str
    device_key: str
    name: str = ""
    transport: TransportKind = TransportKind.USB
    capabilities: CameraCapabilities = field(default_factory=CameraCapabilities)
    registered_at: str = ""


@dataclass(slots=True)
class CameraContext:
    """Mutable per-camera runtime context (never shared across cameras).

    Attributes:
        descriptor: Persistent registration record.
        connection_state: Current connection state.
        stream_state: Current streaming/recording state.
        frames_received: Frames accepted from transport.
        frames_dropped: Frames dropped by bounded-queue backpressure.
        recordings_completed: Successful recording sessions.
        last_error: Most recent error message, when any.
        metadata: Free-form per-camera values (e.g. last session path).
    """

    descriptor: CameraDescriptor
    connection_state: ConnectionState = ConnectionState.DISCONNECTED
    stream_state: StreamState = StreamState.IDLE
    frames_received: int = 0
    frames_dropped: int = 0
    recordings_completed: int = 0
    last_error: str = ""
    metadata: dict[str, object] = field(default_factory=dict)

    @property
    def camera_id(self) -> str:
        """Return this context's camera identifier."""
        return self.descriptor.camera_id

    @property
    def is_connected(self) -> bool:
        """Return True when the transport link is up."""
        return self.connection_state is ConnectionState.CONNECTED


@dataclass(frozen=True, slots=True)
class StreamHealth:
    """Health snapshot for one camera stream.

    Attributes:
        camera_id: Camera identifier.
        connection_state: Connection state.
        stream_state: Stream state.
        frames_received: Total frames accepted.
        frames_dropped: Total frames dropped (backpressure).
        recordings_completed: Completed recordings.
        uptime_seconds: Seconds since worker start (0 when stopped).
        last_error: Most recent error, when any.
    """

    camera_id: str
    connection_state: ConnectionState
    stream_state: StreamState
    frames_received: int
    frames_dropped: int
    recordings_completed: int
    uptime_seconds: float
    last_error: str = ""


@dataclass(frozen=True, slots=True)
class DetectionEvent:
    """One detection-pipeline observation attributed to a camera.

    Produced by an injected frame sink (the real CV pipeline lives
    on another branch and plugs in here); the multi-camera layer
    never fabricates detections itself.

    Attributes:
        camera_id: Source camera identifier.
        kind: Detection/event kind from the sink (e.g. ``person``).
        timestamp: Observation time (hook-supplied).
        detail: Optional sink-provided detail string.
    """

    camera_id: str
    kind: str
    timestamp: float
    detail: str = ""


@dataclass(frozen=True, slots=True)
class RecordingSessionResult:
    """Outcome of one camera recording session.

    Attributes:
        camera_id: Originating camera.
        success: Whether an encrypted recording was finalized.
        encrypted_path: Vault ``.enc`` path when successful.
        recording_id: Vault recording id when successful.
        duration_seconds: Measured session duration.
        frames_captured: Frames encoded.
        error: Failure detail, or ``None`` on success.
    """

    camera_id: str
    success: bool
    encrypted_path: Path | None = None
    recording_id: str = ""
    duration_seconds: float = 0.0
    frames_captured: int = 0
    error: str | None = None
