# Unified security platform

One facade over every subsystem: vault encryption, SQLite indexing,
multi-camera streaming, CV detection/tracking/events, playback, and
export — plus user-video ingestion and a natural-language request
router. Built on `intergration-branch` by merging `download-videos`
(storage/export/multicam) and integrating the `ai-recognition`
library (detection/tracking/events/interfaces under their original
top-level packages). All source branches remain untouched.

## Components

- `system.py` — `SecuritySystem` facade: vault+indexer, registry,
  stream manager factory, ingestion, search, export, playback,
  analysis, health.
- `ingestion.py` — uploaded video: probe (OpenCV) → stream-encrypt
  into the vault → index with `source=upload`, empty camera_id.
- `detection_adapter.py` — runs the real YOLO/ByteTrack/EventEngine
  over decrypted frames (in memory, no plaintext file); persists
  rows to the `detections` table (schema v2) and truthful
  `<class>_detected` tags. Detector injectable for tests.
- `router.py` — deterministic NL parser → typed intent → subsystem
  dispatch. Ambiguous requests return a clarification question;
  user text is never executed as code.

## Usage

```powershell
python -m unified ask --vault portable_vault "find recordings from camera 1 yesterday"
python -m unified ask --vault portable_vault "show me all recordings containing a person"
python -m unified ask --vault portable_vault "export recording <id> to clip.mkv"
python -m unified ask --vault portable_vault "analyze recording <id>"
python -m unified ask --vault portable_vault "system health"
python -m unified upload --vault portable_vault path\to\video.mp4
python -m unified search --vault portable_vault --camera camera_1
```

Programmatic:

```python
from unified import SecuritySystem, RequestRouter

system = SecuritySystem("portable_vault", master_password)
system.create_vault()                      # first run only
result = system.ingest_upload("clip.mp4")  # encrypted + indexed
report = system.analyze(result.recording_id)
response = RequestRouter(system).handle("find recordings containing a person")
system.lock()
```

## Verified

- 131+9 unified tests pass (upload→encrypt→index→search→detect→
  events→router export/health; two-camera concurrency; clarification).
- Live: real YOLO26n over webcam frames through ingest→analyze
  (35 detections, 7 events stored, class search hits).

## Limitations

- Real CV detection requires local weights (`models/yolo26n.pt`,
  merged from `ai-recognition`); without them analysis reports a
  clear error instead of guessing.
- The ai-recognition demo entry points (`main.py`, `demo_live.py`,
  `tools/webcam_capture.py`) were intentionally **not** merged —
  its library packages were; the unified CLI/facade is the entry.
- Router is a deterministic parser for the documented phrasings,
  not an LLM; unsupported phrasing yields clarification, never a
  guessed execution.
- Bluetooth transport remains unverified on hardware (see
  `multicam/README.md`).
