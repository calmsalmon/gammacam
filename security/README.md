# Encrypted video vault (`security/`)

Portable, cross-platform, owner-controlled encrypted storage for
camera recordings. A vault is a plain directory you can copy to a
USB drive, external disk, or another computer (Windows, Linux, or
macOS) and open with its master password alone — fully offline, no
machine/account/hardware binding, no cloud, no telemetry.

## Cryptographic design

- **AES-256-GCM** authenticated encryption for all wrapping and data.
- **Argon2id** key derivation: master password → 256-bit KEK
  (defaults: 3 iterations, 64 MiB memory, parallelism 1; stored
  per-vault in non-secret config).
- **Envelope encryption:** a random 256-bit vault master key is
  generated at setup and wrapped (AES-GCM) under the password KEK.
  The master key is never written to disk in plaintext.
- **Per-recording keys:** each recording gets a fresh random data
  key, wrapped under the master key. Chunk nonces are unique random
  12-byte values; sequence number, recording id, vault id, and the
  final-marker flag are bound into each chunk's authenticated data,
  so reordering, truncation, tampering, or mixing files between
  vaults is detected and rejected.
- **Streaming:** 1 MiB chunks; whole files are never loaded into
  memory. Output is written to a temp file and atomically renamed
  only after full verification.

Measured on this machine (32 MiB): ~354 MiB/s encrypt,
~417 MiB/s decrypt (`python -m security benchmark`).

## Vault layout

```
vault_config.json   wrapped master key + Argon2id params (no secrets)
recordings/*.enc    encrypted chunk streams
metadata/*.json     non-secret recording metadata
temporary/          scratch space
```

## Commands

Passwords are entered with echo disabled and never printed, logged,
or stored. For scripts, `VAULT_PASSWORD` env var is accepted
(discouraged — visible to same-user processes).

```powershell
pip install -r requirements.txt        # setup only

# create (optionally with a one-time recovery key)
python -m security create --vault portable_vault
python -m security create --vault portable_vault --recovery

# export one recording to a playable file (validated, atomic;
# extension auto-corrected to the true container, e.g. .mkv)
python -m security export --vault portable_vault <id> --destination clip.mp4

# record 10 s from the camera straight into the vault
python -m security record --vault portable_vault --camera 0

# list / retrieve (decrypted exports are PLAINTEXT video)
python -m security list --vault portable_vault
python -m security retrieve --vault portable_vault <recording-id> --destination clip.mp4

# change password (re-wraps key only; recordings untouched)
python -m security change-password --vault portable_vault

# performance
python -m security benchmark --size-mb 32
```

## Video export

`export_recording(vault, recording_id, destination, overwrite=False)`
returns a structured `ExportResult`. Decryption produces the
original encoded bytes bit-for-bit (**no re-encoding** — codec,
container, resolution, fps, timestamps all preserved), written to a
temp file in the destination directory, validated (size vs
authenticated metadata, OpenCV open+decode, resolution match), then
atomically renamed. Failures delete the temp file; the `.enc`
original is only ever read. The destination suffix is corrected to
the detected container (Matroska → `.mkv`, MP4 → `.mp4`, AVI →
`.avi`). Exports are plaintext — outside vault protection.

## Programmatic use

```python
from camera import CameraConfig, CameraManager, VideoRecorder
from security import VaultManager, RecordingRetriever

vault = VaultManager("portable_vault")
vault.open_with_password(master_password)   # or open_with_recovery_key(...)

def encrypt_after_record(result):
    meta = vault.store_recording(result.output_path,
                                 duration_seconds=result.actual_duration_seconds,
                                 width=result.width, height=result.height,
                                 fps=result.actual_fps,
                                 frame_count=result.frames_captured,
                                 camera_index=result.camera_index,
                                 codec=result.codec)
    return vault.recording_path(meta.recording_id)

recorder = VideoRecorder(CameraManager(CameraConfig()),
                         on_recorded=encrypt_after_record)
result = recorder.record(duration_seconds=10)
print(result.encrypted_path)

exported = RecordingRetriever(vault).decrypt_recording(
    result_id, "clip.mp4", overwrite=False)
vault.lock()
```

## Plaintext-free recording (default)

`python -m security record` now streams by default — **no plaintext
video file is created at any point**:

```
camera frames → FFmpeg stdin (rawvideo) → FFmpeg stdout (H.264/Matroska)
  → bounded queue → vault chunk encryption → recordings/*.enc
```

- FFmpeg comes from the bundled `imageio-ffmpeg` binary (setup via
  `pip install -r requirements.txt`), falling back to a system
  `ffmpeg` on PATH. If neither exists, recording fails with a clear
  error — it never silently falls back to plaintext files.
- Encoded output is streamed in bounded blocks (256 KiB reads,
  8-block queue); encryption happens concurrently with capture.
  A failed/aborted encode discards the staged `.enc.part` in
  `temporary/` — nothing valid-looking is finalized.
- Streamed recordings use the **identical vault format** as
  file-based ones; exports are `.mkv` (H.264) instead of `.mp4`.
- `--legacy-file` opts back into the old temp-plaintext workflow
  (kept for compatibility; not recommended).

Remaining plaintext exposure: frames and encoder buffers exist in
RAM during capture (CPython cannot guarantee RAM erasure; crash
dumps may contain memory), and explicit `retrieve` exports are
plaintext by design.

## Security notes & limitations

- **Lost password = lost vault** (unless recovery was enabled and
  its key kept). There is deliberately no backdoor.
- Possession of the password is indistinguishable from ownership in
  software; anyone with the password can open the vault.
- Decrypted exports (`retrieve`) are ordinary plaintext video.
- Filesystem permissions are best-effort hardening only; the
  encryption is the protection.
- Inactivity auto-lock (default 300 s in `VaultManager`) forgets
  the master key from memory.

## Tests

```powershell
python -m unittest discover -s tests -t .
```

75 tests total (36 camera + 39 security/streaming): authentication,
integrity (tamper/truncation/reorder/cross-vault/metadata),
portability to a copied directory, recovery key rules, storage
failure cleanup, camera→vault→retrieval integration, and
plaintext-free streaming (asserts no video files are created,
encoder failure finalizes nothing) — all without hardware except
one real-FFmpeg roundtrip test.
Cross-platform: the format is byte-identical on every OS; only
Windows was exercised on real hardware here (Linux/macOS unverified).
