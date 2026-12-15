# GammaCam - NeoDev 2026

> **Disclaimer:** This entire project was vibe coded — written with
> AI assistance during a hackathon sprint. Review the code before
> relying on it, especially the security-sensitive parts.

Offline-first, local-first security camera platform. Live view,
encrypted recording, playback/search, and system health from a
bundled web UI — with **no internet, Wi-Fi, account, or subscription
required**.

## Hackathon Team

Team AlphaTech:

- [Vaibhav K](https://github.com)
- [Bokang Cui](https://github.com)
- [Aris Chan](https://github.com/calmsalmon)
- [Aaron George](https://github.com)
- [Alex Shevkoplyas](https://github.com/MrShevCoding)
- [Aydan Jia](https://github.com)

## Overview

NeoDev 2026 records USB (and IP / Bluetooth-bridge / mock) cameras
into a portable AES-256-GCM encrypted vault with a local SQLite
index, and serves live footage, playback, download, search, events,
and health through a single local web UI. Everything runs on one
computer: camera capture, FFmpeg encoding, object detection, and
encryption are all local.

## Key Features

- **Local web UI** — live MJPEG preview (1/2/4/9/16 layouts), camera
  management, recordings, search, events, and system health
- **Camera support** — USB webcams (Logitech CH2783 verified),
  Ethernet/IP cameras, a Bluetooth bridge, and a clearly badged mock
  demo camera
- **Plaintext-free recording** — camera frames → FFmpeg (H.264) →
  vault chunk encryption; no intermediate plaintext video file
- **Encrypted vault** — AES-256-GCM with Argon2id master-password
  key derivation, envelope encryption, per-recording keys, and
  tamper/truncation/reorder/cross-vault detection
- **Recording index** — SQLite metadata index with tags, search,
  sort/pagination, recovery reconciliation, and verified playback
  and export of encrypted recordings
- **Multi-camera streaming** — concurrent streams feeding the same
  vault/index/export pipeline
- **Object detection** — Ultralytics YOLO on local frames when a
  model file is present; honestly reported unavailable otherwise
- **Unified platform** — natural-language request router over vault,
  index, cameras, playback, and export
- **Offline-first** — loopback-only by default (`127.0.0.1`), no
  CDN assets, no telemetry, no cloud calls

## How It Works

```text
                    +-------------------+
  USB / IP / BT --> | CameraManager /   |  live preview (MJPEG)
  bridge / mock     | multicam streams  |
                    +-------------------+
                              |
                    StreamingRecorder (FFmpeg stdin/stdout)
                              |
                    +-------------------+
                    | VaultManager      |  AES-256-GCM chunks
                    +-------------------+
                              |
                    data/vault/*.enc
                              |
                    +-------------------+
   Browser <------> |  app (HTTP UI)    |  record / play / search
                    +-------------------+
                              |
                    storage (SQLite index, tags)
```

- The web UI ([app/](app/)) talks to the modules through adapters:
  live preview fans MJPEG frames to the browser, recording reuses
  the plaintext-free `camera.StreamingRecorder` → vault pipeline.
- Each recording is stored as an encrypted chunk stream plus a
  non-secret metadata sidecar, and indexed in SQLite for search,
  tags, and playback without decryption.
- Playback/download decrypt through a verified export path; the
  `.enc` original is never modified.

## Technology Stack

| Component | Technology |
|---|---|
| Language | Python 3.11+ |
| Web UI | Bundled HTML/CSS/JS served by the app (no framework) |
| Camera capture | OpenCV (`opencv-python`) |
| Video encoding | FFmpeg via `imageio-ffmpeg` (bundled binary) |
| Encryption | AES-256-GCM (`cryptography`) |
| Key derivation | Argon2id (`argon2-cffi`) |
| Detection | Ultralytics YOLO (`models/yolo26n.pt`) |
| Index | SQLite (built-in `sqlite3`) |
| Testing | `unittest` + `pytest` (UI layer) |

## Security Architecture

- **Master password → KEK:** Argon2id derives a 256-bit
  key-encryption key from the master password with a per-vault
  random salt (defaults: 3 iterations, 64 MiB memory, parallelism 1;
  stored in the vault config, never the password itself).
- **Envelope encryption:** A random 256-bit vault master key is
  wrapped (AES-256-GCM) under the password-derived KEK. The master
  key is never written to disk in plaintext.
- **Per-recording keys:** Each recording gets a fresh random data
  key, wrapped under the vault master key. Data is encrypted in
  1 MiB AES-GCM chunks with unique random nonces; sequence numbers,
  recording id, vault id, and a final-marker flag are bound into
  each chunk's authenticated data, so reordering, truncation,
  tampering, or mixing files between vaults is detected.
- **Atomic output:** Encryption/decryption write to a temporary
  file and atomically rename only after full verification.
- **Recovery key (optional):** When enabled at vault creation, a
  random recovery key wraps the same master key independently and
  is shown to the owner once.
- **Auto-lock:** Unlocked key material is forgotten after a
  configurable inactivity period (default 300 s in `VaultManager`).

## Camera Support

| Kind | Connection | Notes |
|---|---|---|
| USB | DirectShow via OpenCV (`python -m camera discover`) | Logitech CH2783 verified; never auto-substitutes indices |
| Ethernet / IP | RTSP / MJPEG URL on the local network | Works on an isolated LAN with no internet |
| Bluetooth bridge | `tools/bluetooth_bridge_server.py` on a bridge device | The CH2783 has no native Bluetooth video; a bridge is required |
| Mock | Synthetic demo frames | Badged "MOCK — DEMO ONLY"; never confused with real footage |

## Installation

```powershell
git clone https://github.com/calmsalmon/gammacam.git
cd neodev-2026
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Requirements: Windows, Python 3.11+, and (optionally) a USB camera.

Fully offline install is supported — see
[docs/OFFLINE_INSTALL.md](docs/OFFLINE_INSTALL.md).

## Configuration

| Variable | Purpose |
|---|---|
| `VAULT_PASSWORD` | Scripted vault password (discouraged interactively) |
| `VAULT_NEW_PASSWORD` | Scripted new password for `change-password` |
| `NEODEV_DATA_DIR` | Data directory override (default `./data`) |

`data/cameras.json` holds camera definitions (seeded on first run
with one mock demo camera and one USB slot). The vault, index, and
exports live under `data/` — override with `--data-dir`.

## Running the Application

Start the web UI (primary entry point):

```powershell
python -m app            # http://127.0.0.1:8765
python -m app --offline  # force offline-mode reporting
python -m app --host 127.0.0.1 --port 8766 --data-dir .\data
```

First run: open the URL, go to **Recordings → Create vault**
(12+ character password), then **Live monitoring → Start** on a
camera.

Command-line modules (used by the UI internally, also runnable
directly):

```powershell
python -m camera discover
python -m camera record --camera 0 --duration 10
python -m security create --vault portable_vault
python -m security record --vault portable_vault --camera 0
python -m security list --vault portable_vault
python -m security retrieve --vault portable_vault <recording-id> --destination clip.mp4
python -m storage --help
python -m multicam --help
python -m unified --help
```

## Project Structure

```text
.
├── app/             Local web UI (python -m app)
│   ├── server.py, config.py, live_stream.py
│   ├── adapters/    camera / detection / storage adapters
│   ├── templates/, static/
├── camera/          USB camera discovery and recording
├── security/        AES-256-GCM encrypted vault
├── storage/         SQLite recording index (tags, search, playback)
├── multicam/        Concurrent multi-camera streaming
├── unified/         Integrated platform + NL request router
├── detection/       YOLO detection (local model files)
├── core/, events/, interfaces/, tracking/, video/, output/
├── dashboard/       Optional Flask dashboard
├── models/          Local model weights (yolo26n.pt) — not committed
├── tools/           Bluetooth bridge server
├── data/            Runtime data (vault/, exports/ — gitignored)
├── docs/            PRD + offline install guide
├── tests/, tests_ui/
├── requirements.txt
└── README.md
```

## Security Considerations

- **Lost password = lost vault** (unless a recovery key was enabled
  and kept). There is deliberately no backdoor.
- Anyone who possesses the master password can open the vault.
- Decrypted exports are ordinary plaintext video and are no longer
  vault-protected.
- Frames and encoder buffers exist in RAM during capture; CPython
  cannot guarantee secure memory erasure.
- The UI binds to loopback (`127.0.0.1`) by default.
- Detection never fabricates events: without a local model it
  reports unavailable.

## Future Development

- Live detection overlays in the web UI once the local-AI path is
  fully wired
- Bluetooth bridge hardware validation
- Linux/macOS real-hardware verification

## License

No license file is present in this repository. All rights reserved
by the authors unless otherwise stated.

See also: [docs/OFFLINE_INSTALL.md](docs/OFFLINE_INSTALL.md),
[camera/README.md](camera/README.md), [security/README.md](security/README.md),
[storage/README.md](storage/README.md), [multicam/README.md](multicam/README.md),
[unified/README.md](unified/README.md).
