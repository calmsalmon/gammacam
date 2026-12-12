# NeoDev 2026 — Local, offline installation & operation

NeoDev 2026 is a **free, local-first security platform**. Core
functionality — starting the app, dashboard, live camera footage,
recording, AES-256-GCM encryption, playback, download, search,
events, and health — requires **no internet, no Wi-Fi, no account,
no subscription, and no paid service**. Everything essential
(scripts, styles, icons/fonts fall back to system fonts) is bundled
locally; the UI never loads assets from a CDN.

Optional integrations that could cost money are **not** used by the
core application. A Bluetooth camera may need its vendor's local
driver/library on the bridge device (see §4) — that is a hardware
driver choice, not an application fee. Local AI (on the
`ai-recognition` branch) uses locally installed model files
(e.g. `models/yolo26n.pt`); nothing is downloaded at runtime.

## 1. Requirements

- Windows 10/11 (Linux is supported by the same code paths where
  drivers allow; DirectShow USB capture is Windows-specific, the
  rest is portable).
- Python 3.11+ (developed/tested on 3.14).
- Optional but recommended: a USB camera (Logitech CH2783 UVC),
  Ethernet/IP cameras on your local network, or a Bluetooth camera
  with a bridge device.

## 2. Install (one-time, may use internet once — or copy wheels offline)

```powershell
git clone https://github.com/calmsalmon/neodev-2026.git
cd neodev-2026
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

`requirements.txt` contains only free/open-source packages:
OpenCV, NumPy, `cryptography`, `argon2-cffi`, and `imageio-ffmpeg`
(bundled FFmpeg binary — no separate system FFmpeg install needed).
pytest is only needed to run the UI tests
(`pip install pytest`).

Fully offline install: on another machine run
`pip download -r requirements.txt -d wheels`, copy the `wheels/`
folder over, then `pip install --no-index --find-links wheels -r requirements.txt`.

## 3. Start locally (including fully offline)

```powershell
python -m app            # http://127.0.0.1:8765
# options:
python -m app --host 127.0.0.1 --port 8765 --data-dir .\data --offline
```

- `--offline` forces offline-mode reporting (the header indicator
  shows “Offline mode”); local features are unaffected.
- Without `--offline` the app probes connectivity in the background
  and reports **Online / Local network only / Disconnected**
  separately from per-camera state. Losing the internet mid-session
  changes only that indicator — cameras, recording, search, and
  playback keep working.
- Default data lives in `./data` (override with `--data-dir` or the
  `NEODEV_DATA_DIR` environment variable):
  - `data/vault/` — encrypted recordings (existing vault format),
    metadata sidecars, and `database/recordings.db` (SQLite index).
  - `data/cameras.json` — camera definitions (created on first run
    with one labelled **mock demo** camera and one USB camera slot).
  - `data/exports/` — transient validated exports during download.
- No account or external auth is needed to start. The vault
  password is yours alone: 12+ characters, enforced by the existing
  password policy. It is never stored by the app. Losing it means
  recordings cannot be decrypted (use the optional one-time
  recovery key at creation if you enable it).

First run:

1. Open `http://127.0.0.1:8765` in any modern browser (all assets
   are served locally by the app itself).
2. **Recordings page → Create vault** (12+ character password).
   Optionally enable the recovery key and save it somewhere safe —
   it is shown once.
3. **Live monitoring → Start** on a camera to see real footage.
4. Record/search/play/download from the Recordings page — all local.

## 4. Connecting cameras (no Wi-Fi required)

| Kind | How | Notes |
|---|---|---|
| **USB** (priority 1) | Plug in the Logitech CH2783 (or any UVC webcam). Cameras page: kind **USB**, device index `0` (try `1`, `2`… if unsure — discover with `python -m camera discover`). | DirectShow on Windows via the existing `camera.CameraManager`. The app never silently substitutes a different index. |
| **Ethernet / IP** (priority 2–3) | Wired Ethernet or any local-network IP camera. Cameras page: kind **Ethernet / IP**, URL like `rtsp://192.168.1.50/stream` or an MJPEG URL. | Works on an isolated LAN with no internet. Credentials, if any, stay in `data/cameras.json` on this computer. |
| **Bluetooth bridge** | Cameras page: kind **Bluetooth bridge**, bridge host/port of the bridge device. Run `tools/bluetooth_bridge_server.py` on the bridge computer (see `tools/` docstring): it pairs with the Bluetooth camera, encodes frames, and forwards them over local Ethernet/loopback using the existing `multicam` packet framing. | The CH2783 itself has **no native Bluetooth video**; a bridge device is required. Until bridge hardware is attached, the UI reports the bridge as unreachable honestly — it never fabricates Bluetooth footage. |
| **Mock** | Kind **Mock**. | Demo only. Every frame is stamped “MOCK CAMERA — DEMO ONLY” and the UI badges it MOCK. Never confused with real footage. |

Live views support single, 2, 4, 9, and 16-camera layouts, custom
selection (checkboxes), per-camera full-screen, and grouping
(the group label on the Cameras page). Only selected streams are
decoded; a hard cap (16 by default) prevents accidental overload.
Each tile shows connection type, live status, and the real error
when a camera is disconnected; reconnect uses bounded exponential
backoff (5 attempts) and then reports **disconnected**.

USB caveat: Windows allows one program to own a USB camera. While
live preview owns it, a direct recording start reports the conflict
instead of failing silently — stop preview first, or record via
`python -m multicam record` (which shares the multicam pipeline).
Ethernet/Bluetooth/IP sources are previewed through the same
service and recorded through the multicam pipeline.

## 5. Recording, encryption, playback, search — all local

- Recordings go through the existing plaintext-free pipeline
  (`camera.StreamingRecorder` → FFmpeg → `VaultManager.store_stream`,
  two-phase commit into the AES-256-GCM vault). No competing
  encryption system, no plaintext video file, no cloud storage.
- If the internet drops mid-recording, local recording continues
  (camera + computer permitting). If power is lost without backup
  power (UPS), recording necessarily stops; on restart the vault
  and index recover, and interrupted staged recordings are
  discarded rather than presented as valid.
- Search queries the local SQLite index (metadata only — nothing
  is decrypted to search). Playback/download decrypt through the
  existing validated export path; the `.enc` original is never
  modified.
- Local AI detection (when the `ai-recognition` branch is merged
  and a local model file such as `models/yolo26n.pt` is present)
  runs on-device with no cloud inference. Until then the UI
  honestly reports detection as **unavailable** with the reason.

## 6. Configuration

`data/cameras.json` is plain JSON you can edit while the app is
stopped, or manage from the Cameras page. Each entry: `camera_id`,
`name`, `kind` (`usb` | `ethernet_ip` | `bluetooth_bridge` |
`mock`), `device_index`, `source_url`, `bridge_host`,
`bridge_port`, `group`, `width`, `height`, `fps`, `enabled`.

Storage location: move/change `--data-dir` to put the vault on a
bigger local drive. The vault folder is self-contained and portable
(copy the whole `data/vault` directory to another computer running
this app and unlock with the same password).

## 7. Troubleshooting (offline)

| Symptom | Check |
|---|---|
| Page does not open | App prints `http://127.0.0.1:8765` at startup. Use that exact host/port. Try `--port 8766` if 8765 is taken. |
| “Vault locked” on Record | Recordings page → Unlock with your vault password. |
| USB camera tile shows error | `python -m camera discover` lists usable indices. Close other apps using the camera (Teams/Zoom/browser). Confirm you picked the right index — the app never substitutes devices. |
| Ethernet camera unreachable | No internet is needed, but the camera must be reachable on the local network: same subnet, correct IP/URL and credentials, camera web UI loads in a browser on this computer. |
| Bluetooth tile shows unreachable | Bridge server must be running on the bridge device with the paired Bluetooth camera streaming; host/port must match. See `tools/bluetooth_bridge_server.py`. |
| Recording says preview owns camera | Stop the live preview tile, then record (Windows single-owner USB rule). |
| MJPEG stutters | Reduce selected cameras/resolution, or use a wired Ethernet path. Only selected streams decode. |
| Forgot vault password | Use the recovery key if you enabled it at creation. Without it, existing recordings cannot be decrypted — create a new vault for new recordings (old `.enc` files stay readable only with the original password). |
| “Detection unavailable” | Expected until `ai-recognition` is merged + a local model file exists. Everything else works; detection never fabricates events. |

## 8. Tests

```powershell
python -m unittest discover -s tests -t .   # backend suite (131 tests)
python -m pytest tests_ui -q                # UI layer (26 tests)
```

UI tests cover the offline HTTP API (no external assets), mock live
preview stamping, disconnect honesty, stream caps, and the full
mock record → encrypt → search → play → download path through the
real vault. Real-hardware acceptance (physical USB camera footage,
cable pulls, multi-camera hardware) must be run with hardware
attached; see the acceptance list in the task/PR description —
results are recorded honestly per-test rather than assumed.
