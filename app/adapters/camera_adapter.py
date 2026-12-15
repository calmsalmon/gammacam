"""CameraAdapter interface and implementations.

Every camera kind reaches the rest of the application through this
one interface, so the UI and LiveStreamService never depend on
OpenCV, drivers, RTSP details, or bridge framing directly:

- USB (Logitech CH2783 and other UVC cameras) via the existing
  ``camera.CameraManager``.
- Ethernet/IP cameras via an OpenCV RTSP/MJPEG source URL.
- Bluetooth cameras via ``multicam.BluetoothBridgeTransport``
  (a bridge device forwards framed packets over local TCP/Ethernet;
  live preview decodes the forwarded encoded stream with FFmpeg).
- Mock cameras via ``multicam.SimulatedTransport`` frames. Mock is
  demo-only and is always labelled as such in the UI/domain model.
"""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Iterator
from typing import Protocol

from app.models import CameraConfigEntry, ConnectionKind

__all__ = [
    "BluetoothBridgeCameraAdapter",
    "CameraAdapter",
    "EthernetCameraAdapter",
    "FrameSourceError",
    "MockCameraAdapter",
    "UsbCameraAdapter",
    "build_adapter",
    "decode_encoded_stream_to_frames",
]


class FrameSourceError(RuntimeError):
    """A camera source could not be opened or stopped delivering."""


class CameraAdapter(Protocol):
    """Uniform frame source for every camera connection kind."""

    def open(self) -> None:
        """Open the camera. Raises FrameSourceError on failure."""

    def close(self) -> None:
        """Release the camera. Safe to call repeatedly."""

    def frames(self, stop_event: threading.Event) -> Iterator[object]:
        """Yield raw BGR frames (NumPy arrays) until stopped/failed."""

    @property
    def is_open(self) -> bool:
        """Return True while the underlying device is open."""

    @property
    def width(self) -> int:
        """Return the actual/reported frame width (0 if unknown)."""

    @property
    def height(self) -> int:
        """Return the actual/reported frame height (0 if unknown)."""


def build_adapter(entry: CameraConfigEntry) -> CameraAdapter:
    """Create the adapter matching a camera definition.

    Args:
        entry: Persisted camera definition.

    Returns:
        CameraAdapter: Kind-appropriate frame source.
    """
    if entry.kind is ConnectionKind.USB:
        return UsbCameraAdapter(entry)
    if entry.kind is ConnectionKind.ETHERNET_IP:
        return EthernetCameraAdapter(entry)
    if entry.kind is ConnectionKind.BLUETOOTH_BRIDGE:
        return BluetoothBridgeCameraAdapter(entry)
    return MockCameraAdapter(entry)


def decode_encoded_stream_to_frames(
    chunks: Iterator[bytes],
    entry: CameraConfigEntry,
    stop_event: threading.Event,
    ffmpeg_path: str | None,
) -> Iterator[object]:
    """Decode an encoded (Matroska) byte stream into BGR frames.

    Used for Bluetooth-bridge preview: the bridge forwards the same
    encoded stream the multicam recorder consumes, so preview and
    recording stay consistent. Decoding uses the bundled FFmpeg
    (``imageio-ffmpeg``) writing raw BGR frames to stdout.

    Args:
        chunks: Encoded video blocks.
        entry: Camera definition (for dimensions).
        stop_event: Set to end iteration.
        ffmpeg_path: FFmpeg executable, or None to auto-locate.

    Yields:
        object: Decoded BGR frames.

    Raises:
        FrameSourceError: When FFmpeg is unavailable or dies.
    """
    from camera.streaming_recorder import find_ffmpeg

    ffmpeg = ffmpeg_path or find_ffmpeg()
    if ffmpeg is None:
        raise FrameSourceError(
            "FFmpeg is not available; cannot decode Bluetooth bridge stream"
        )
    width = entry.width or 1280
    height = entry.height or 720
    frame_bytes = width * height * 3
    process = subprocess.Popen(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-i", "-", "-an",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdin is not None and process.stdout is not None

    feeder_error: list[str] = []

    def _feed() -> None:
        try:
            for block in chunks:
                if stop_event.is_set():
                    break
                process.stdin.write(block)  # type: ignore[union-attr]
        except (BrokenPipeError, OSError) as err:
            feeder_error.append(str(err))
        finally:
            try:
                process.stdin.close()
            except (BrokenPipeError, OSError):
                pass

    thread = threading.Thread(target=_feed, daemon=True, name=f"bt-feed-{entry.camera_id}")
    thread.start()
    buffer = bytearray()
    try:
        while not stop_event.is_set():
            block = process.stdout.read(frame_bytes)  # type: ignore[union-attr]
            if not block:
                break
            buffer.extend(block)
            while len(buffer) >= frame_bytes:
                import numpy as np

                raw = bytes(buffer[:frame_bytes])
                del buffer[:frame_bytes]
                yield np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 3)).copy()
        if feeder_error and process.poll() not in (None, 0):
            raise FrameSourceError(
                f"Bluetooth bridge stream failed for {entry.camera_id}: {feeder_error[0]}"
            )
        thread.join(timeout=2.0)
    finally:
        if process.poll() is None:
            process.terminate()
        thread.join(timeout=2.0)


class UsbCameraAdapter:
    """Real USB cameras through the existing CameraManager."""

    def __init__(self, entry: CameraConfigEntry) -> None:
        self._entry = entry
        self._manager: object | None = None

    def open(self) -> None:
        """Open the USB device (never substitutes another index)."""
        from camera.camera_manager import CameraManager
        from camera.config import CameraConfig

        config = CameraConfig(
            camera_index=self._entry.device_index,
            width=self._entry.width,
            height=self._entry.height,
            fps=self._entry.fps,
        )
        manager = CameraManager(config)
        try:
            manager.open()  # type: ignore[attr-defined]
        except Exception as err:
            raise FrameSourceError(
                f"USB camera {self._entry.camera_id} (index "
                f"{self._entry.device_index}) could not be opened: {err}"
            ) from err
        self._manager = manager

    def close(self) -> None:
        """Release the USB device."""
        manager, self._manager = self._manager, None
        if manager is not None:
            manager.close()  # type: ignore[attr-defined]

    @property
    def is_open(self) -> bool:
        """Return True while the manager holds a capture."""
        return self._manager is not None and bool(getattr(self._manager, "is_open", False))

    @property
    def width(self) -> int:
        """Return the negotiated width (config value before open)."""
        info = getattr(self._manager, "info", None) if self._manager else None
        return int(info.width) if info is not None else self._entry.width

    @property
    def height(self) -> int:
        """Return the negotiated height (config value before open)."""
        info = getattr(self._manager, "info", None) if self._manager else None
        return int(info.height) if info is not None else self._entry.height

    def frames(self, stop_event: threading.Event) -> Iterator[object]:
        """Yield frames from the open USB camera."""
        if self._manager is None:
            raise FrameSourceError(f"{self._entry.camera_id} is not open")
        failures = 0
        while not stop_event.is_set():
            frame = self._manager.try_read_frame()  # type: ignore[attr-defined]
            if frame is None:
                failures += 1
                if failures >= 30:
                    raise FrameSourceError(
                        f"USB camera {self._entry.camera_id} stopped "
                        "delivering frames (disconnected?)"
                    )
                time.sleep(0.05)
                continue
            failures = 0
            yield frame


class EthernetCameraAdapter:
    """Wired-Ethernet / local-IP cameras via RTSP or MJPEG URL."""

    def __init__(self, entry: CameraConfigEntry) -> None:
        self._entry = entry
        self._capture: object | None = None

    def open(self) -> None:
        """Open the local network video source."""
        if not self._entry.source_url:
            raise FrameSourceError(
                f"Ethernet camera {self._entry.camera_id} has no source URL configured"
            )
        import cv2

        capture = cv2.VideoCapture(self._entry.source_url)
        if not capture.isOpened():
            raise FrameSourceError(
                f"Ethernet camera {self._entry.camera_id} could not be "
                "opened (check the local network address/credentials; "
                "internet access is not required)"
            )
        self._capture = capture

    def close(self) -> None:
        """Release the capture handle."""
        capture, self._capture = self._capture, None
        if capture is not None:
            capture.release()  # type: ignore[attr-defined]

    @property
    def is_open(self) -> bool:
        """Return True while the capture handle exists."""
        return self._capture is not None

    @property
    def width(self) -> int:
        """Return the reported width (config value before open)."""
        if self._capture is None:
            return self._entry.width
        import cv2

        return int(self._capture.get(cv2.CAP_PROP_FRAME_WIDTH)) or self._entry.width  # type: ignore[attr-defined]

    @property
    def height(self) -> int:
        """Return the reported height (config value before open)."""
        if self._capture is None:
            return self._entry.height
        import cv2

        return int(self._capture.get(cv2.CAP_PROP_FRAME_HEIGHT)) or self._entry.height  # type: ignore[attr-defined]

    def frames(self, stop_event: threading.Event) -> Iterator[object]:
        """Yield frames from the network source."""
        if self._capture is None:
            raise FrameSourceError(f"{self._entry.camera_id} is not open")
        failures = 0
        while not stop_event.is_set():
            ok, frame = self._capture.read()  # type: ignore[attr-defined]
            if not ok or frame is None:
                failures += 1
                if failures >= 30:
                    raise FrameSourceError(
                        f"Ethernet camera {self._entry.camera_id} stopped "
                        "delivering frames (disconnected?)"
                    )
                time.sleep(0.05)
                continue
            failures = 0
            yield frame


class BluetoothBridgeCameraAdapter:
    """Bluetooth camera preview through a local bridge device.

    The CH2783 has no native Bluetooth video, so a bridge (e.g. a
    small computer running ``tools/bluetooth_bridge_server.py``)
    terminates the Bluetooth link and forwards the
    ``multicam`` packet-framed encoded stream over local TCP
    (Ethernet or loopback — never Wi-Fi/internet). This adapter
    reuses ``BluetoothBridgeTransport`` + PacketReassembler and
    decodes the forwarded stream to frames with FFmpeg.
    """

    def __init__(self, entry: CameraConfigEntry) -> None:
        self._entry = entry
        self._transport: object | None = None
        self._descriptor: object | None = None

    def open(self) -> None:
        """Connect to the bridge over the local network."""
        if not self._entry.bridge_host or not self._entry.bridge_port:
            raise FrameSourceError(
                f"Bluetooth bridge camera {self._entry.camera_id} has no "
                "bridge host/port configured"
            )
        from multicam.models import CameraCapabilities, CameraDescriptor, TransportKind
        from multicam.transport import BluetoothBridgeTransport

        self._descriptor = CameraDescriptor(
            camera_id=self._entry.camera_id,
            device_key=f"btbridge:{self._entry.bridge_host}:{self._entry.bridge_port}",
            name=self._entry.name,
            transport=TransportKind.BLUETOOTH_BRIDGE,
            capabilities=CameraCapabilities(
                width=self._entry.width,
                height=self._entry.height,
                fps=self._entry.fps,
                transports=(TransportKind.BLUETOOTH_BRIDGE,),
            ),
        )
        self._transport = BluetoothBridgeTransport(
            self._entry.bridge_host, self._entry.bridge_port
        )
        try:
            self._transport.connect(self._descriptor)  # type: ignore[attr-defined]
        except Exception as err:
            raise FrameSourceError(
                f"Bluetooth bridge for {self._entry.camera_id} unreachable "
                f"at {self._entry.bridge_host}:{self._entry.bridge_port}: {err}"
            ) from err

    def close(self) -> None:
        """Disconnect from the bridge."""
        if self._transport is not None:
            self._transport.disconnect(self._entry.camera_id)  # type: ignore[attr-defined]
        self._transport = None

    @property
    def is_open(self) -> bool:
        """Return True while the bridge socket is connected."""
        return self._transport is not None and bool(
            self._transport.is_connected(self._entry.camera_id)  # type: ignore[attr-defined]
        )

    @property
    def width(self) -> int:
        """Return the configured stream width."""
        return self._entry.width

    @property
    def height(self) -> int:
        """Return the configured stream height."""
        return self._entry.height

    def frames(self, stop_event: threading.Event) -> Iterator[object]:
        """Yield decoded frames from the forwarded bridge stream."""
        if self._transport is None:
            raise FrameSourceError(f"{self._entry.camera_id} is not open")
        chunks = self._transport.frames(self._entry.camera_id, stop_event)  # type: ignore[attr-defined]
        yield from decode_encoded_stream_to_frames(
            chunks, self._entry, stop_event, None
        )


class MockCameraAdapter:
    """Demo-only synthetic frames (clearly labelled, never real footage)."""

    def __init__(self, entry: CameraConfigEntry) -> None:
        self._entry = entry
        self._open = False

    def open(self) -> None:
        """Mark the mock source open (no hardware touched)."""
        self._open = True

    def close(self) -> None:
        """Mark the mock source closed."""
        self._open = False

    @property
    def is_open(self) -> bool:
        """Return True after open() until close()."""
        return self._open

    @property
    def width(self) -> int:
        """Return the configured mock width."""
        return self._entry.width

    @property
    def height(self) -> int:
        """Return the configured mock height."""
        return self._entry.height

    def frames(self, stop_event: threading.Event) -> Iterator[object]:
        """Yield synthetic frames decoded from SimulatedTransport.

        Falls back to simple generated arrays when FFmpeg is absent
        so mock preview still works, but never disguises itself:
        every frame is stamped MOCK CAMERA by the live service.
        """
        if not self._open:
            raise FrameSourceError(f"{self._entry.camera_id} is not open")
        import numpy as np

        width = max(16, self._entry.width)
        height = max(16, self._entry.height)
        seed = sum(self._entry.camera_id.encode()) % 256
        index = 0
        period = max(1.0, 1.0 / max(self._entry.fps, 1.0))
        while not stop_event.is_set():
            frame = np.zeros((height, width, 3), dtype=np.uint8)
            frame[:] = (30, 30 + seed // 4, 60)
            x0 = (index * 7) % max(1, width - 40)
            y0 = (index * 3) % max(1, height - 40)
            frame[y0 : y0 + 40, x0 : x0 + 40] = (255, 255, 255)
            yield frame
            index += 1
            time.sleep(period)

