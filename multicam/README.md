# Multi-camera streaming

Concurrent multi-camera capture feeding the **existing** vault
encryption, SQLite indexing, search, playback, and export pipeline.
No second recording or encryption system was built.

## Architecture

```
multicam/
  registry.py       persistent camera identities (cameras.json in vault)
  transport.py      CameraTransport protocol + implementations
  stream_manager.py per-camera workers, bounded queues, reconnect
  models.py         CameraContext, StreamHealth, DetectionEvent, ...
  __main__.py       CLI (add/cameras/record/record-all/status/search/export)
```

- **Registry:** cameras keep stable ids (`camera_0`, `camera_1`, …)
  keyed by physical device key, persisted across restarts; duplicate
  strict registration is rejected.
- **Transports** (independent of recording/encryption):
  - `UsbTransport` — real USB cameras via existing `CameraManager`
    + FFmpeg encode. **Verified path** (single physical camera here).
  - `SimulatedTransport` — synthetic encoded frames via FFmpeg,
    with packet fragmentation, injected disconnects for testing.
  - `BluetoothBridgeTransport` — config-ready TCP bridge client
    with packet reassembly/timeout handling. **Not verified on
    hardware:** the Logitech CH2783 is USB/UVC with no native
    Bluetooth video; a bridge device would be required and its
    framing validated before reliance.
- **StreamManager:** one producer thread + bounded queue per camera.
  Recording sessions apply backpressure (recorded data never
  silently dropped); live blocks drop-oldest when idle and are
  counted separately. Reconnect with exponential backoff; one
  camera's failure never affects others. Detection sink hook
  (`set_detection_sink`) receives `(camera_id, block)` and returns
  attributed `DetectionEvent`s — the real CV pipeline lives on the
  unmerged `ai-recognition` branch and plugs in here; this layer
  fabricates no detections.

## Recording integration

Each session streams into the existing vault chunk encryption
(two-phase commit: staged `.enc.part` → atomic finalize + index).
`VaultManager` encryption now runs outside the vault lock
(key-snapshot), so concurrent cameras record truly in parallel.
SQLite indexing is thread-safe (serialized by the DB lock).

## Commands

```powershell
python -m multicam add --vault portable_vault --device usb:0 --transport usb
python -m multicam add --vault portable_vault --device sim:porch --transport simulated
python -m multicam cameras --vault portable_vault
python -m multicam record --vault portable_vault --camera camera_0 --duration 10
python -m multicam record-all --vault portable_vault --duration 10
python -m multicam status --vault portable_vault
python -m multicam search --vault portable_vault --camera camera_1
python -m multicam export --vault portable_vault <id> --camera camera_1 --destination clip.mkv
```

## Tests

```powershell
python -m unittest discover -s tests -t .   # 131 tests
```

9 multicam tests (simulated transport): registry persistence,
packet reassembly, concurrent dual recording + per-camera indexed
metadata, disconnect isolation/reconnect, detection attribution,
cross-camera search/export, fragmented transport + playback,
threaded indexing regression. **Simulated testing only** — real
dual-USB-camera and Bluetooth-bridge operation remain unverified.
