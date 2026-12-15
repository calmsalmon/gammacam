# Product Scope

NeoDev 2026 is an offline-first, local security camera application:
live view, encrypted recording, playback/search, and system health
from a bundled web UI — no internet, account, or subscription
required.

**Implemented:**

- Local web UI (`python -m app`, <http://127.0.0.1:8765>) with live
  MJPEG preview for USB, Ethernet/IP, Bluetooth-bridge, and mock
  cameras
- Plaintext-free recording pipeline into an AES-256-GCM encrypted
  vault (Argon2id master password, per-recording keys)
- SQLite recording index with tags, metadata search, and in-memory
  playback of encrypted recordings
- Multi-camera streaming (`multicam`), unified platform router
  (`unified`), events, and detection interfaces
- Detection via Ultralytics YOLO when a local model file is present
  (`detection/`, `models/yolo26n.pt`); honestly reported unavailable
  otherwise

**Known limitations:**

- Bluetooth camera support requires a bridge device running
  `tools/bluetooth_bridge_server.py`; the CH2783 has no native
  Bluetooth video.
- Windows allows one owner per USB camera; stop live preview before
  a direct USB recording, or record through the multicam pipeline.
- Real-hardware acceptance depends on attached cameras.

See the top-level [README](../README.md) and
[OFFLINE_INSTALL.md](OFFLINE_INSTALL.md) for usage.
