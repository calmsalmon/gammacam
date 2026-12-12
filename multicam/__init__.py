"""Multi-camera streaming integration layer.

Importing this package opens no cameras and starts no threads.
Public interface: :class:`CameraRegistry`, :class:`StreamManager`,
transports (:class:`UsbTransport`, :class:`SimulatedTransport`,
:class:`BluetoothBridgeTransport`), and the multicam models.
Recording, encryption, indexing, search, playback, and export all
reuse the existing ``security/`` and ``storage/`` implementations.
"""

from __future__ import annotations

from multicam.exceptions import (
    CameraNotRegisteredError,
    DuplicateCameraError,
    MultiCamError,
    StreamError,
    TransportError,
)
from multicam.models import (
    CameraCapabilities,
    CameraContext,
    CameraDescriptor,
    ConnectionState,
    DetectionEvent,
    RecordingSessionResult,
    StreamHealth,
    StreamState,
    TransportKind,
)
from multicam.registry import CameraRegistry, new_device_key
from multicam.stream_manager import DetectionSink, StreamManager
from multicam.transport import (
    BluetoothBridgeTransport,
    CameraTransport,
    PacketReassembler,
    SimulatedTransport,
    UsbTransport,
    encode_packet,
)

__all__ = [
    "BluetoothBridgeTransport",
    "CameraCapabilities",
    "CameraContext",
    "CameraDescriptor",
    "CameraNotRegisteredError",
    "CameraRegistry",
    "CameraTransport",
    "ConnectionState",
    "DetectionEvent",
    "DetectionSink",
    "DuplicateCameraError",
    "MultiCamError",
    "PacketReassembler",
    "RecordingSessionResult",
    "SimulatedTransport",
    "StreamError",
    "StreamHealth",
    "StreamManager",
    "StreamState",
    "TransportError",
    "TransportKind",
    "UsbTransport",
    "encode_packet",
    "new_device_key",
]
