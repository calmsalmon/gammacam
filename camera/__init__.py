"""Modular USB camera capture package.

This package is self-contained and import-safe: importing it never
opens a camera, starts a recording, or executes application logic.
The larger application depends only on this public interface:

- :class:`CameraConfig` — validated capture settings
- :class:`CameraManager` — discovery, connection, frame access
- :class:`VideoRecorder` — timed clip recording
- :class:`RecordingResult` / :class:`CameraInfo` — structured results
- Camera exceptions (see :data:`__all__`)

Example::

    from pathlib import Path

    from camera import CameraConfig, CameraManager, VideoRecorder

    config = CameraConfig(camera_index=0, output_dir=Path("recordings"))
    manager = CameraManager(config)
    recorder = VideoRecorder(manager)
    result = recorder.record(duration_seconds=10)
    if result.is_success:
        print("saved:", result.output_path)

For future vision-pipeline integration, pass the same manager's
``read_frame()`` output (or ``try_read_frame()``) to any frame
consumer; recording to disk is entirely optional.
"""

from __future__ import annotations

from camera.camera_manager import CameraManager
from camera.config import CameraConfig
from camera.exceptions import (
    CameraConfigurationError,
    CameraError,
    CameraInUseError,
    CameraNotFoundError,
    FrameAcquisitionError,
    RecordingError,
    VideoWriterError,
)
from camera.models import CameraInfo, CameraStatus, RecordingResult, RecordingStatus
from camera.streaming_recorder import StreamingRecorder
from camera.video_recorder import VideoRecorder

__all__ = [
    "CameraConfig",
    "CameraConfigurationError",
    "CameraError",
    "CameraInUseError",
    "CameraInfo",
    "CameraManager",
    "CameraNotFoundError",
    "CameraStatus",
    "FrameAcquisitionError",
    "RecordingError",
    "RecordingResult",
    "RecordingStatus",
    "StreamingRecorder",
    "VideoRecorder",
    "VideoWriterError",
]
