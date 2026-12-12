"""Bluetooth bridge server: Bluetooth camera -> local TCP forwarding.

The Logitech CH2783 is a USB/UVC camera with no native Bluetooth
video, so Bluetooth cameras need a bridge: a small computer (or
similar device) that pairs with the Bluetooth camera over the air,
captures its frames, encodes them, and forwards the encoded stream
to this application over your local wired Ethernet/loopback using
the existing ``multicam`` packet framing
(``[4-byte BE sequence][4-byte BE length][payload]``).

This server runs on the bridge device. It is a documented,
config-driven starting point: fill in ``capture_bluetooth_frames``
for your specific Bluetooth camera/bridge hardware, then this
forwarder handles packet framing, TCP serving on the LAN, and
reconnection notification. Nothing here requires Wi-Fi or internet
access between the bridge and this application — a direct Ethernet
cable or the same isolated LAN works.

Run on the bridge device::

    python bluetooth_bridge_server.py --port 9876

Optional third-party note: Bluetooth pairing/capture for a specific
camera model may require that vendor's free local driver/library.
That cost (if any) is a hardware/driver choice, not a requirement
of the NeoDev application itself; no paid API is involved.
"""

from __future__ import annotations

import argparse
import socket
import threading
import time
from collections.abc import Iterator

from multicam.transport import encode_packet

__all__ = ["BluetoothBridgeServer", "capture_bluetooth_frames", "main"]


def capture_bluetooth_frames() -> Iterator[bytes]:
    """Yield encoded Matroska blocks from the paired Bluetooth camera.

    TODO(hardware): implement for your bridge camera. A typical
    implementation opens the Bluetooth-paired camera with OpenCV
    (``cv2.VideoCapture`` on its OS device) or the vendor SDK,
    encodes frames with FFmpeg (libx264, Matroska), and yields
    encoded blocks — exactly like ``UsbTransport.frames`` does for
    USB cameras. Until real bridge hardware is wired in, this
    generator yields nothing so the server stays idle rather than
    fabricating footage.
    """
    return
    yield b""  # pragma: no cover - makes this a generator


class BluetoothBridgeServer:
    """Serve framed encoded blocks to one local client at a time.

    Args:
        port: TCP port to listen on (local network only).
        host: Bind address (default all local interfaces; set to a
            LAN/Ethernet address to restrict).
    """

    def __init__(self, port: int, host: str = "0.0.0.0") -> None:
        self._port = port
        self._host = host
        self._stop = threading.Event()

    def stop(self) -> None:
        """Signal the server loop to exit."""
        self._stop.set()

    def serve_forever(self) -> None:
        """Accept the UI client and forward framed blocks until stopped."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((self._host, self._port))
            server.listen(1)
            server.settimeout(1.0)
            while not self._stop.is_set():
                try:
                    client, _addr = server.accept()
                except (socket.timeout, TimeoutError):
                    continue
                with client:
                    self._forward(client)

    def _forward(self, client: socket.socket) -> None:
        """Forward captured blocks with multicam packet framing."""
        sequence = 0
        try:
            for block in capture_bluetooth_frames():
                if self._stop.is_set():
                    break
                if not block:
                    continue
                client.sendall(encode_packet(sequence, block))
                sequence += 1
                time.sleep(0.001)
        except OSError:
            # Client went away (UI stopped the stream); wait for the
            # next connection — this is normal bridge operation.
            pass


def main() -> None:
    """Console entry point (runs on the bridge device)."""
    parser = argparse.ArgumentParser(
        description="Bluetooth-to-Ethernet bridge forwarder (local network only)"
    )
    parser.add_argument("--port", type=int, default=9876)
    parser.add_argument("--host", default="0.0.0.0")
    args = parser.parse_args()
    server = BluetoothBridgeServer(args.port, args.host)
    print(
        f"Bluetooth bridge listening on {args.host}:{args.port} "
        "(local network only; no internet/Wi-Fi required)"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.stop()


if __name__ == "__main__":
    main()
