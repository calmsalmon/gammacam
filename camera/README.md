# Camera capture module

Standalone, production-ready USB camera capture for the Logitech
CH2783 (and similar UVC webcams). Records a timed clip (10 s by
default) to a configurable folder, and returns a structured result —
the calling application never parses console output.

The package is isolated from the rest of the project: importing it
never opens a camera, no existing files were changed to add it, and
the future vision pipeline can consume frames directly via
`CameraManager.read_frame()` / `try_read_frame()` without recording
to disk first.

## Requirements

- Windows, Python 3.11+, camera connected over USB
- `pip install -r requirements.txt` (OpenCV + NumPy; setup only)

## Camera discovery

```powershell
python -m camera discover          # probes indices 0..3, lists available devices
python -m camera discover --max-index 6
```

Nothing is auto-substituted: if the configured index is unavailable,
recording fails with a clear error naming that index.

## Standalone recording

```powershell
python -m camera record --camera 0 --duration 10
python -m camera record --camera 1 --width 1280 --height 720 --fps 30 --output-dir recordings
```

Output: `recordings/recording_YYYYMMDD_HHMMSS.mp4` (never overwrites;
a counter suffix is added when needed). The console reports actual
resolution, measured fps, frame count, and measured duration — the
device's negotiated values, which may differ from the request.

## Integration example

```python
from pathlib import Path

from camera import CameraConfig, CameraManager, VideoRecorder

config = CameraConfig(
    camera_index=0,                 # explicit; never auto-fallback
    width=1280, height=720, fps=30,
    duration_seconds=10,
    output_dir=Path("recordings"),
)
manager = CameraManager(config)
recorder = VideoRecorder(manager)

result = recorder.record()          # or recorder.record(duration_seconds=5)
if result.is_success:
    print("saved:", result.output_path)
    print(result.frames_captured, "frames @", round(result.actual_fps, 1), "fps")
else:
    print("failed:", result.error)
```

For live vision-pipeline use, open the manager and hand frames to any
consumer; recording is optional:

```python
with CameraManager(config) as camera:
    frame = camera.read_frame()    # numpy array -> your detector
```

## Configuration

`CameraConfig` fields: `camera_index`, `width`, `height`, `fps`,
`duration_seconds`, `output_dir`, `codec_preference`
(`("mp4v", "avc1", "MJPG")` — MJPG falls back to `.avi`),
`use_directshow` (Windows), `verify_frames`. Invalid values raise
`CameraConfigurationError` at construction.

## Tests (no hardware needed)

```powershell
python -m unittest discover -s tests -t .
```

All tests use fake capture/writer objects and a scripted clock —
no camera required and no real 10-second waits.

## Known limitations

- Actual fps depends on the camera/USB bus; the recorder measures
  and reports it rather than assuming the requested rate.
- Some codecs (e.g. `avc1`) need a system codec pack; `mp4v` ships
  with OpenCV, and `MJPG`/`.avi` is the last-resort fallback.
- Access is synchronous on the calling thread (no background
  threads); callers needing concurrency wrap it themselves.
- Two indices may report the same physical device on some Windows
  setups; always configure the index you verified with `discover`.
