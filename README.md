# neodev-2026
Repository for NeoDev 2026. Made by team AlphaTech, consisting of:

* **[Vaibhav K](https://github.com)
* **[Bokang Cui](https://github.com)
* **[Aris Chan](https://github.com)
* **[Aaron George](https://github.com)
* **[Alex Shevkoplyas](https://github.com/MrShevCoding)
* **[Aydan Jia](https://github.com)

## Modules

- **[camera/](camera/README.md)** — Logitech USB camera discovery and
  10-second recording (`python -m camera discover|record`).
- **[security/](security/README.md)** — portable, offline, AES-256-GCM
  encrypted video vault (Argon2id master password, per-recording keys,
  copyable to any computer/OS; `python -m security ...`).
- **[storage/](storage/README.md)** — SQLite recording index inside the
  vault: automatic indexing, tags, metadata search/sort/pagination,
  recovery reconciliation, and direct in-memory playback of encrypted
  recordings (`python -m storage ...`).
- **[multicam/](multicam/README.md)** — concurrent multi-camera
  streaming (USB verified path + simulated transport; Bluetooth
  bridge ready but unverified) feeding the same vault/index/export
  pipeline (`python -m multicam ...`).
- **[unified/](unified/README.md)** ? the integrated platform:
  user-video ingestion, detection analysis stored/searchable in the
  index, and a natural-language request router over vault, index,
  cameras, playback, and export (`python -m unified ...`).

## Local security UI (offline-first)

Free, local-first web UI: real live camera footage (USB Logitech
CH2783, Ethernet/IP, Bluetooth-bridge), encrypted local recording,
playback/download/search, events, and system health — with **no
internet, Wi-Fi, account, or subscription required**. See
**[docs/OFFLINE_INSTALL.md](docs/OFFLINE_INSTALL.md)** for install,
startup, camera connection, storage configuration, and
troubleshooting.

```powershell
python -m app          # http://127.0.0.1:8765 (works fully offline)
python -m app --offline
```

The UI talks to the modules below through adapters
([app/adapters/](app/adapters/)): `LiveStreamService` fans MJPEG
frames to the browser, recording reuses the existing
plaintext-free `StreamingRecorder` → vault pipeline, and detection
reports honestly unavailable until the local-AI branch is merged.

## Quick start

```powershell
pip install -r requirements.txt
python -m camera discover
python -m security create --vault portable_vault
python -m security record --vault portable_vault --camera 0
python -m security list --vault portable_vault
python -m security retrieve --vault portable_vault <recording-id> --destination clip.mp4
python -m unittest discover -s tests -t .
```
