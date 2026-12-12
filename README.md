# neodev-2026
Repository for NeoDev 2026. Made by team AlphaTech.

## Modules

- **[camera/](camera/README.md)** — Logitech USB camera discovery and
  10-second recording (`python -m camera discover|record`).
- **[security/](security/README.md)** — portable, offline, AES-256-GCM
  encrypted video vault (Argon2id master password, per-recording keys,
  copyable to any computer/OS; `python -m security ...`).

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
