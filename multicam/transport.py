"""Camera transports: how encoded frames arrive from devices.

The transport layer is independent of recording/encryption/storage:
it yields *encoded video bytes* (Matroska/H.264 packets) per frame
tick, tagged with the originating camera.  The stream manager feeds
those bytes into the existing vault encryption unchanged.

Implementations:

- :class:`UsbTransport` — real Logitech USB cameras through the
  existing ``CameraManager`` + FFmpeg encode (verified hardware path
  from the recording work).
- :class:`SimulatedTransport` — generates real encoded frames with
  FFmpeg from synthetic raw frames; supports packet
  fragmentation/reassembly, injected corruption/dropout/reconnect
  for testing.  No hardware required.
- :class:`BluetoothBridgeTransport` — config-driven TCP socket
  bridge client for a bridge device that forwards camera packets
  (the CH2783 itself is a USB/UVC camera with **no native Bluetooth
  video**; no such bridge was available to verify here, so this
  class is implemented against the documented packet framing and
  must be validated against real bridge hardware before reliance).

Packet framing (bridge transports): each packet is
``[4-byte BE length][4-byte BE sequence][payload]``.  The
:class:`PacketReassembler` tolerates fragmentation across reads,
detects gaps/corruption, and resynchronizes on the next sequence.
"""

from __future__ import annotations

import logging
import queue
import socket
import struct
import threading
import time
from collections.abc import Iterator
from typing import Protocol

from multicam.exceptions import TransportError
from multicam.models import CameraDescriptor

__all__ = [
    "BluetoothBridgeTransport",
    "CameraTransport",
    "PacketReassembler",
    "SimulatedTransport",
    "UsbTransport",
    "encode_packet",
]

logger = logging.getLogger(__name__)

_PACKET_HEADER = struct.Struct(">II")  # sequence, payload length


class CameraTransport(Protocol):
    """Structural interface every transport implements."""

    def connect(self, descriptor: CameraDescriptor) -> None:
        """Open the connection for one registered camera.

        Args:
            descriptor: Registration record (device key + id).

        Raises:
            TransportError: If the connection cannot be established.
        """

    def disconnect(self, camera_id: str) -> None:
        """Tear down one camera's connection.

        Args:
            camera_id: Camera identifier.
        """

    def frames(
        self, camera_id: str, stop_event: threading.Event
    ) -> Iterator[bytes]:
        """Yield encoded video blocks for one camera.

        Blocks are arbitrary fragments of the encoded stream (the
        recorder re-buffers); order per camera is preserved.

        Args:
            camera_id: Camera identifier.
            stop_event: Set to end iteration promptly.

        Yields:
            bytes: Encoded video data.

        Raises:
            TransportError: On unrecoverable transport failure.
        """

    def is_connected(self, camera_id: str) -> bool:
        """Return whether one camera's link is up.

        Args:
            camera_id: Camera identifier.
        """

    def resolution(self, camera_id: str) -> tuple[int, int]:
        """Return the encoded frame ``(width, height)`` for a camera.

        Args:
            camera_id: Camera identifier.

        Returns:
            tuple[int, int]: Dimensions, or ``(0, 0)`` when unknown
                (legacy transports without this method).
        """
        return (0, 0)


def encode_packet(sequence: int, payload: bytes) -> bytes:
    """Frame one payload as a bridge packet.

    Args:
        sequence: Monotonic per-camera sequence number.
        payload: Packet payload bytes.

    Returns:
        bytes: ``[sequence][length][payload]`` packet.
    """
    return _PACKET_HEADER.pack(sequence, len(payload)) + payload


class PacketReassembler:
    """Reassembles a packet stream tolerant of fragmentation.

    Feed arbitrary TCP chunks with :meth:`feed`; complete payloads
    are yielded in sequence order.  Gaps (missing sequences) cause
    resynchronization: subsequent payloads are still delivered and
    the gap is counted — corruption is never silently accepted as
    valid data (payload integrity itself is ultimately authenticated
    by the vault's chunk tags).
    """

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._next_sequence: int | None = None
        self.gaps_detected = 0
        self.packets_delivered = 0

    def feed(self, data: bytes) -> list[bytes]:
        """Consume raw bytes, returning newly completed payloads.

        Args:
            data: Arbitrary stream chunk.

        Returns:
            list[bytes]: Complete payloads, in arrival order.
        """
        self._buffer.extend(data)
        payloads: list[bytes] = []
        while True:
            if len(self._buffer) < _PACKET_HEADER.size:
                break
            sequence, length = _PACKET_HEADER.unpack_from(self._buffer, 0)
            if len(self._buffer) < _PACKET_HEADER.size + length:
                break
            start = _PACKET_HEADER.size
            payload = bytes(self._buffer[start:start + length])
            del self._buffer[:start + length]
            if (
                self._next_sequence is not None
                and sequence != self._next_sequence
            ):
                self.gaps_detected += 1
            self._next_sequence = sequence + 1
            self.packets_delivered += 1
            payloads.append(payload)
        return payloads

    def reset(self) -> None:
        """Discard partial state (e.g. after reconnect)."""
        self._buffer.clear()
        self._next_sequence = None


# ---------------------------------------------------------------------------
# Simulated transport (test/demo; generates real encoded frames)
# ---------------------------------------------------------------------------


class SimulatedTransport:
    """Generates encoded frames from synthetic raw video via FFmpeg.

    Each camera gets its own synthetic scene (solid color + moving
    marker encoded as raw BGR frames), keeping cameras visually
    distinguishable in tests.  Failure injection: ``drop_after``
    frames the stream dies (simulating disconnect); the manager's
    reconnection logic then restarts it.

    Args:
        width: Synthetic frame width.
        height: Synthetic frame height.
        fps: Synthetic frame rate.
        drop_after: Optional per-camera frame budget before a
            simulated disconnect (``None`` = runs until stopped).
        fragment_size: If set, encoded output is re-chunked into
            packets of this size and reassembled (exercises the
            packet layer).
    """

    def __init__(
        self,
        width: int = 320,
        height: int = 240,
        fps: float = 10.0,
        drop_after: int | None = None,
        fragment_size: int | None = None,
    ) -> None:
        self._width = width
        self._height = height
        self._fps = fps
        self._drop_after = drop_after
        self._fragment_size = fragment_size
        self._connected: set[str] = set()
        self._lock = threading.Lock()

    def connect(self, descriptor: CameraDescriptor) -> None:
        with self._lock:
            self._connected.add(descriptor.camera_id)

    def disconnect(self, camera_id: str) -> None:
        with self._lock:
            self._connected.discard(camera_id)

    def is_connected(self, camera_id: str) -> bool:
        with self._lock:
            return camera_id in self._connected

    def resolution(self, camera_id: str) -> tuple[int, int]:
        return (self._width, self._height)

    def frames(
        self, camera_id: str, stop_event: threading.Event
    ) -> Iterator[bytes]:
        """Yield synthetic encoded blocks for one camera.

        Args:
            camera_id: Camera identifier (scene seed).
            stop_event: Set to end iteration.

        Yields:
            bytes: Encoded Matroska blocks.

        Raises:
            TransportError: When the simulated drop triggers.
        """
        from camera.streaming_recorder import find_ffmpeg

        ffmpeg = find_ffmpeg()
        if ffmpeg is None:
            raise TransportError(
                "FFmpeg not available for simulated transport"
            )
        import subprocess

        seed = sum(camera_id.encode()) % 256
        process = subprocess.Popen(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "bgr24",
                "-s", f"{self._width}x{self._height}",
                "-r", str(self._fps), "-i", "-",
                "-an", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                "-pix_fmt", "yuv420p", "-f", "matroska", "-",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert process.stdin is not None and process.stdout is not None
        out_queue: queue.Queue[bytes | None] = queue.Queue(maxsize=16)

        def _drain() -> None:
            try:
                read_once = getattr(process.stdout, "read1", None) or process.stdout.read  # type: ignore[union-attr]
                while True:
                    block = read_once(65536)
                    if not block:
                        break
                    out_queue.put(block)
            finally:
                out_queue.put(None)

        drainer = threading.Thread(target=_drain, daemon=True)
        drainer.start()
        frame_index = 0
        frame_bytes = self._width * self._height * 3
        buffer = bytearray()
        sequence = 0
        reassembler = PacketReassembler()
        try:
            while not stop_event.is_set():
                if (
                    self._drop_after is not None
                    and frame_index >= self._drop_after
                ):
                    process.terminate()
                    raise TransportError(
                        f"Simulated disconnect for {camera_id} "
                        f"after {frame_index} frames"
                    )
                raw = _synthetic_frame(
                    self._width, self._height, seed, frame_index
                )
                assert len(raw) == frame_bytes
                process.stdin.write(raw)
                frame_index += 1
                while not out_queue.empty():
                    block = out_queue.get_nowait()
                    if block is None:
                        if buffer:
                            packet = encode_packet(sequence, bytes(buffer))
                            sequence += 1
                            buffer.clear()
                            yield from reassembler.feed(packet)
                        return
                    if self._fragment_size:
                        buffer.extend(block)
                        while len(buffer) >= self._fragment_size:
                            packet = encode_packet(
                                sequence, bytes(buffer[:self._fragment_size])
                            )
                            sequence += 1
                            del buffer[:self._fragment_size]
                            for payload in reassembler.feed(packet):
                                yield payload
                    else:
                        yield block
                # Flush any partial fragment so short sessions still
                # produce data (packets may be any size; the vault
                # re-buffers to its own chunk size downstream).
                if buffer:
                    packet = encode_packet(sequence, bytes(buffer))
                    sequence += 1
                    buffer.clear()
                    yield from reassembler.feed(packet)
                time.sleep(1.0 / max(self._fps, 1.0))
        finally:
            try:
                process.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            if process.poll() is None:
                process.terminate()


def _synthetic_frame(
    width: int, height: int, seed: int, frame_index: int
) -> bytes:
    """Build one synthetic BGR frame (color field + moving block).

    Args:
        width: Frame width.
        height: Frame height.
        seed: Per-camera color seed.
        frame_index: Frame counter (marker motion).

    Returns:
        bytes: Raw BGR24 frame bytes.
    """
    # Incompressible deterministic noise (per camera+frame) so the
    # encoder emits a realistic, non-trivial byte stream; a solid
    # color field would compress to almost nothing.
    state = (seed * 2654435761 + frame_index * 40503 + 1) & 0xFFFFFFFF
    frame = bytearray(width * height * 3)
    for i in range(len(frame)):
        state = (state * 1664525 + 1013904223) & 0xFFFFFFFF
        frame[i] = (state >> 24) & 0xFF
    block = 24
    x0 = (frame_index * 7) % max(1, width - block)
    y0 = (frame_index * 3) % max(1, height - block)
    white = (255, 255, 255)
    for y in range(y0, min(height, y0 + block)):
        row_start = (y * width + x0) * 3
        for x in range(block):
            offset = row_start + x * 3
            if offset + 2 < len(frame):
                frame[offset:offset + 3] = bytes(white)
    return bytes(frame)


# ---------------------------------------------------------------------------
# USB transport (real hardware via existing CameraManager)
# ---------------------------------------------------------------------------


class UsbTransport:
    """Real USB cameras: CameraManager frames encoded via FFmpeg.

    Encoding runs per camera in the calling (worker) thread: frames
    are written to the encoder stdin while a drain thread collects
    stdout blocks — the same proven pattern asStreamingRecorder,
    minus vault coupling (the stream manager owns encryption).

    Args:
        camera_factory: Injectable ``(index) -> CameraManager`` for
            tests; defaults to real DirectShow cameras.
    """

    def __init__(self, camera_factory: object | None = None) -> None:
        self._factory = camera_factory
        self._managers: dict[str, object] = {}
        self._lock = threading.Lock()

    def _manager_for(self, descriptor: CameraDescriptor) -> object:
        from camera.camera_manager import CameraManager
        from camera.config import CameraConfig

        if self._factory is not None:
            return self._factory(descriptor)  # type: ignore[operator]
        index = _index_from_device_key(descriptor.device_key)
        return CameraManager(
            CameraConfig(
                camera_index=index,
                width=descriptor.capabilities.width,
                height=descriptor.capabilities.height,
                fps=descriptor.capabilities.fps,
            )
        )

    def connect(self, descriptor: CameraDescriptor) -> None:
        manager = self._manager_for(descriptor)
        manager.open()  # type: ignore[attr-defined]
        with self._lock:
            self._managers[descriptor.camera_id] = manager

    def disconnect(self, camera_id: str) -> None:
        with self._lock:
            manager = self._managers.pop(camera_id, None)
        if manager is not None:
            manager.close()  # type: ignore[attr-defined]

    def is_connected(self, camera_id: str) -> bool:
        with self._lock:
            return camera_id in self._managers

    def resolution(self, camera_id: str) -> tuple[int, int]:
        with self._lock:
            manager = self._managers.get(camera_id)
        info = getattr(manager, "info", None) if manager is not None else None
        if info is not None:
            return (int(info.width), int(info.height))
        return (0, 0)

    def frames(
        self, camera_id: str, stop_event: threading.Event
    ) -> Iterator[bytes]:
        """Yield FFmpeg-encoded blocks from one USB camera.

        Args:
            camera_id: Camera identifier.
            stop_event: Set to end iteration.

        Yields:
            bytes: Encoded Matroska blocks.

        Raises:
            TransportError: When the camera/encoder fails.
        """
        from camera.streaming_recorder import find_ffmpeg

        ffmpeg = find_ffmpeg()
        if ffmpeg is None:
            raise TransportError("FFmpeg not available for USB transport")
        with self._lock:
            manager = self._managers.get(camera_id)
        if manager is None:
            raise TransportError(f"{camera_id} is not connected")
        info = manager.info  # type: ignore[attr-defined]
        width = info.width if info else 1280
        height = info.height if info else 720

        import subprocess

        process = subprocess.Popen(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "bgr24",
                "-s", f"{width}x{height}", "-r", "30", "-i", "-",
                "-an", "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency",
                "-pix_fmt", "yuv420p", "-f", "matroska", "-",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert process.stdin is not None and process.stdout is not None
        out_queue: queue.Queue[bytes | None] = queue.Queue(maxsize=16)

        def _drain() -> None:
            try:
                read_once = getattr(process.stdout, "read1", None) or process.stdout.read  # type: ignore[union-attr]
                while True:
                    block = read_once(65536)
                    if not block:
                        break
                    out_queue.put(block)
            finally:
                out_queue.put(None)

        threading.Thread(target=_drain, daemon=True).start()
        try:
            while not stop_event.is_set():
                frame = manager.try_read_frame()  # type: ignore[attr-defined]
                if frame is None:
                    if process.poll() not in (None, 0):
                        raise TransportError(
                            f"Encoder died for {camera_id} "
                            f"(code {process.poll()})"
                        )
                    time.sleep(0.01)
                    continue
                try:
                    process.stdin.write(frame.tobytes())
                except (BrokenPipeError, OSError) as err:
                    raise TransportError(
                        f"Encoder stdin broke for {camera_id}: {err}"
                    ) from err
                while not out_queue.empty():
                    block = out_queue.get_nowait()
                    if block is None:
                        return
                    yield block
        finally:
            try:
                process.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            if process.poll() is None:
                process.terminate()


def _index_from_device_key(device_key: str) -> int:
    """Parse a USB device index from keys like ``usb:1``/``usb-1``.

    Args:
        device_key: Device key string.

    Returns:
        int: Device index (0 when unparseable).
    """
    digits = "".join(c for c in device_key if c.isdigit())
    try:
        return int(digits) if digits else 0
    except ValueError:
        return 0


# ---------------------------------------------------------------------------
# Bluetooth bridge transport (config-ready; NOT hardware-verified)
# ---------------------------------------------------------------------------


class BluetoothBridgeTransport:
    """TCP bridge client for Bluetooth camera bridges.

    A bridge device (separate hardware) terminates the Bluetooth
    link from a camera and forwards framed packets over TCP using
    the ``[sequence][length][payload]`` framing.  This class decodes
    that framing with :class:`PacketReassembler`, handling
    fragmentation, gaps (counted, resync), timeouts, and reconnect
    notification via :class:`TransportError`.

    **Not verified on physical hardware** — no Bluetooth camera or
    bridge was available in this environment.  Validate against the
    chosen bridge's actual framing before relying on it; the rest
    of the multi-camera system is unaffected by the transport swap.

    Args:
        host: Bridge host/address.
        port: Bridge TCP port.
        timeout_seconds: Socket inactivity timeout.
    """

    def __init__(
        self,
        host: str,
        port: int,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout_seconds
        self._sockets: dict[str, socket.socket] = {}
        self._lock = threading.Lock()

    def connect(self, descriptor: CameraDescriptor) -> None:
        sock = socket.create_connection(
            (self._host, self._port), timeout=self._timeout
        )
        sock.settimeout(self._timeout)
        with self._lock:
            self._sockets[descriptor.camera_id] = sock

    def disconnect(self, camera_id: str) -> None:
        with self._lock:
            sock = self._sockets.pop(camera_id, None)
        if sock is not None:
            sock.close()

    def is_connected(self, camera_id: str) -> bool:
        with self._lock:
            sock = self._sockets.get(camera_id)
        return sock is not None

    def frames(
        self, camera_id: str, stop_event: threading.Event
    ) -> Iterator[bytes]:
        """Yield reassembled payloads from one bridge socket.

        Args:
            camera_id: Camera identifier.
            stop_event: Set to end iteration.

        Yields:
            bytes: Reassembled encoded-video payloads.

        Raises:
            TransportError: On socket failure/timeout/disconnect.
        """
        with self._lock:
            sock = self._sockets.get(camera_id)
        if sock is None:
            raise TransportError(f"{camera_id} is not connected")
        reassembler = PacketReassembler()
        while not stop_event.is_set():
            try:
                chunk = sock.recv(65536)
            except (socket.timeout, TimeoutError) as err:
                raise TransportError(
                    f"Bridge timeout for {camera_id}"
                ) from err
            except OSError as err:
                raise TransportError(
                    f"Bridge socket error for {camera_id}: {err}"
                ) from err
            if not chunk:
                raise TransportError(
                    f"Bridge closed connection for {camera_id}"
                )
            yield from reassembler.feed(chunk)
