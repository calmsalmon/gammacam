"""Configuration for camera capture and recording.

``CameraConfig`` is a plain, validated value object.  It holds no
hardware state and can be constructed freely; validation happens at
construction time so invalid settings fail fast with a clear error
instead of failing mid-recording.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from camera.exceptions import CameraConfigurationError

__all__ = ["CameraConfig", "DEFAULT_CODEC_PREFERENCE"]


# Preferred MP4 codecs in order.  "mp4v" is bundled with OpenCV on
# Windows; "avc1" requires a system codec pack; "MJPG" is a safe
# fallback that writes .avi containers (handled by the recorder).
DEFAULT_CODEC_PREFERENCE: tuple[str, ...] = ("mp4v", "avc1", "MJPG")


@dataclass(frozen=True, slots=True)
class CameraConfig:
    """Settings for one camera and its recordings.

    Attributes:
        camera_index: Operating-system device index.  Explicitly
            configured by the caller; the module never silently
            falls back to a different index.
        width: Requested frame width in pixels (default 1280).
        height: Requested frame height in pixels (default 720).
        fps: Requested frame rate (default 30).
        duration_seconds: Default recording length (default 10 s).
        output_dir: Directory recordings are written to.  Created
            automatically; recordings are never written elsewhere.
        codec_preference: Four-character codec codes tried in order.
        use_directshow: On Windows, open via DirectShow for lower
            latency and reliable device names.
        verify_frames: Frames to read during open-verification.
    """

    camera_index: int = 0
    width: int = 1280
    height: int = 720
    fps: float = 30.0
    duration_seconds: float = 10.0
    output_dir: Path = field(default_factory=lambda: Path("recordings"))
    codec_preference: tuple[str, ...] = DEFAULT_CODEC_PREFERENCE
    use_directshow: bool = True
    verify_frames: int = 3

    def __post_init__(self) -> None:
        """Validate the configuration eagerly.

        Raises:
            CameraConfigurationError: If any value is out of range.
        """
        if self.camera_index < 0:
            raise CameraConfigurationError(
                f"camera_index must be >= 0, got {self.camera_index}"
            )
        if self.width <= 0 or self.height <= 0:
            raise CameraConfigurationError(
                f"width/height must be positive, got "
                f"{self.width}x{self.height}"
            )
        if self.fps <= 0:
            raise CameraConfigurationError(
                f"fps must be positive, got {self.fps}"
            )
        if self.duration_seconds <= 0:
            raise CameraConfigurationError(
                f"duration_seconds must be positive, got "
                f"{self.duration_seconds}"
            )
        if not self.codec_preference:
            raise CameraConfigurationError(
                "codec_preference must not be empty"
            )
        for codec in self.codec_preference:
            if len(codec) != 4:
                raise CameraConfigurationError(
                    f"codec codes must be 4 characters, got {codec!r}"
                )
        if self.verify_frames < 1:
            raise CameraConfigurationError(
                f"verify_frames must be >= 1, got {self.verify_frames}"
            )
        # Normalize output_dir to a Path without touching the disk.
        object.__setattr__(self, "output_dir", Path(self.output_dir))

    @property
    def resolution(self) -> tuple[int, int]:
        """Return the requested resolution as ``(width, height)``."""
        return (self.width, self.height)

    def with_duration(self, duration_seconds: float) -> CameraConfig:
        """Return a copy with a different default recording duration.

        Args:
            duration_seconds: New duration in seconds.

        Returns:
            CameraConfig: A validated copy.
        """
        if duration_seconds <= 0:
            raise CameraConfigurationError(
                f"duration_seconds must be positive, got {duration_seconds}"
            )
        return CameraConfig(
            camera_index=self.camera_index,
            width=self.width,
            height=self.height,
            fps=self.fps,
            duration_seconds=float(duration_seconds),
            output_dir=self.output_dir,
            codec_preference=self.codec_preference,
            use_directshow=self.use_directshow,
            verify_frames=self.verify_frames,
        )

    def with_output_dir(self, output_dir: Path | str) -> CameraConfig:
        """Return a copy writing recordings to a different directory.

        Args:
            output_dir: New output directory.

        Returns:
            CameraConfig: A validated copy.
        """
        return CameraConfig(
            camera_index=self.camera_index,
            width=self.width,
            height=self.height,
            fps=self.fps,
            duration_seconds=self.duration_seconds,
            output_dir=Path(output_dir),
            codec_preference=self.codec_preference,
            use_directshow=self.use_directshow,
            verify_frames=self.verify_frames,
        )
