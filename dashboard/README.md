# Dashboard (127.0.0.1 only)

Localhost web dashboard over the unified security system — the
recovered successor to the `feature/camera-backend` Flask prototype
(hardcoded camera, plaintext JPEG snapshots, no vault), rebuilt
properly on the real pipeline:

- Camera cards with health + live MJPEG preview (USB or simulated).
  **Simulated cameras are badged and frame-watermarked
  "SIMULATED — NOT SECURITY FOOTAGE".**
- Recording search (metadata API), events API, health API.
- In-memory playback (`/play/<id>`) — progressive authenticated
  decryption, no plaintext files.
- Downloads (`/download/<id>`) — the one explicit plaintext export,
  via the validated `export_recording` path; server temp copy is
  deleted after sending.
- Password is taken from `VAULT_PASSWORD`/hidden prompt at startup
  and **never** accepted over HTTP. Binds 127.0.0.1 only.

```powershell
pip install -r requirements.txt
$env:VAULT_PASSWORD = "..."
python -m dashboard --vault portable_vault --port 5000
# http://127.0.0.1:5000
```

Tests: `tests/test_dashboard.py` (10 tests: index, cameras API with
SIMULATED marking, recordings search, health, download integrity,
404s, preview streaming, no-password-over-HTTP) plus a live-socket
smoke during development. The dev server warning from Flask is
expected for this local-only tool.
