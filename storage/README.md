# Storage: indexing, tagging, search & direct playback

SQLite-backed metadata index for vault recordings, plus in-memory
direct playback. Encryption stays entirely in
[`security/`](../security/README.md) — this layer only touches
finalized `.enc` files and their metadata. The database lives inside
the vault (`database/recordings.db`) so it travels with recordings;
it contains **no keys and no video data**.

## Schema (v1, `PRAGMA user_version`; migrations are additive only)

- `recordings`: recording_id (PK), filename, storage_path, timestamp,
  duration_seconds, camera_id, file_size, encryption_algorithm,
  encryption_version, verification_status, description, event_type,
  created_at. Indexes on timestamp, camera_id, event_type, created_at.
- `tags`: tag_id (PK), name (UNIQUE, normalized lowercase).
- `recording_tags`: (recording_id, tag_id) composite PK, foreign keys
  with cascade deletes.

## Workflow

Recording finalizes in the vault → `VaultManager` hook indexes it →
automatic tags derive from metadata only (`camera_0`, `date_YYYY-MM-DD`,
`morning|afternoon|evening|night`, `recording_source`). No
person/vehicle/motion tags are ever guessed — a future CV module
sets `event_type` / tags when real detection exists.

## Commands

```powershell
python -m storage init     --vault portable_vault
python -m storage list     --vault portable_vault [--page 1 --page-size 50]
python -m storage search   --vault portable_vault --camera camera_0 --tag motion_detected --sort newest
python -m storage tags     --vault portable_vault
python -m storage tag      --vault portable_vault <id> <tag>
python -m storage untag    --vault portable_vault <id> <tag>
python -m storage recover  --vault portable_vault   # reconcile files vs index
python -m storage play     --vault portable_vault <id>   # prompts for password
```

Search filters: id substring, date range, camera, event type, ALL
tags, duration/size ranges. Sorts: newest/oldest/shortest/longest/
smallest/largest. All metadata-only — searching never decrypts.

## Direct playback

`PlaybackManager` streams authenticated chunks
(`EncryptionManager.decrypt_iter`) into an FFmpeg decoder pipe,
showing raw frames via OpenCV (or an injected sink for headless use).
The `.enc` file is opened read-only; **no plaintext file is created**.
Authentication is per-chunk before bytes reach the decoder, and the
completion marker is verified at the end; failure aborts playback.

Verified on this machine: a 10 s, 103-frame 1280×720 recording
played back fully in memory with zero plaintext files in the vault.

## Recovery

`storage recover` reports (and re-indexes, when a valid metadata
sidecar exists) orphaned `.enc` files, database rows with missing
files, and unparseable sidecars. It never fabricates metadata or
modifies encrypted payloads.

## Tests

```powershell
python -m unittest discover -s tests -t .
```

107 tests total (32 new for storage: indexing/duplicates/migrations/
FK enforcement, tagging lifecycle, combined search + pagination,
playback incl. tamper rejection and no-plaintext-files assertion,
recovery paths). Linux/macOS unverified on real hardware.
