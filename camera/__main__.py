"""Standalone command-line entry point for the camera package.

Examples:
    Discover cameras:
        python -m camera discover

    Record a 10-second clip from camera 0 into ./recordings:
        python -m camera record --camera 0 --duration 10

    Record with explicit settings:
        python -m camera record --camera 1 --width 1280 --height 720
                                --fps 30 --output-dir recordings

This entry point is a thin wrapper over the public API; the main
application should import the package instead of invoking this CLI.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from camera.config import CameraConfig
from camera.exceptions import CameraError
from camera.camera_manager import CameraManager
from camera.video_recorder import VideoRecorder

__all__ = ["main"]


def _add_record_args(parser: argparse.ArgumentParser) -> None:
    """Add recording options to a subparser.

    Args:
        parser: Subparser to extend.
    """
    parser.add_argument(
        "--camera", type=int, default=0,
        help="Camera device index (default: 0). Never auto-substituted.",
    )
    parser.add_argument(
        "--width", type=int, default=1280,
        help="Requested frame width (default: 1280).",
    )
    parser.add_argument(
        "--height", type=int, default=720,
        help="Requested frame height (default: 720).",
    )
    parser.add_argument(
        "--fps", type=float, default=30.0,
        help="Requested frame rate (default: 30).",
    )
    parser.add_argument(
        "--duration", type=float, default=10.0,
        help="Recording length in seconds (default: 10).",
    )
    parser.add_argument(
        "--output-dir", type=Path, default=Path("recordings"),
        help="Directory for recordings (default: recordings).",
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments.

    Args:
        argv: Argument list; defaults to ``sys.argv[1:]``.

    Returns:
        argparse.Namespace: Parsed options.
    """
    parser = argparse.ArgumentParser(
        prog="camera",
        description="Logitech USB camera capture (discover / record)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    discover_parser = subparsers.add_parser(
        "discover", help="Probe camera indices and list available devices"
    )
    discover_parser.add_argument(
        "--max-index", type=int, default=4,
        help="Probe indices 0..N-1 (default: 4).",
    )

    record_parser = subparsers.add_parser(
        "record", help="Record a timed clip from one camera"
    )
    _add_record_args(record_parser)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the CLI.

    Args:
        argv: Optional argument list (for testing).

    Returns:
        int: Exit code (0 = success).
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = parse_args(argv)
    try:
        if args.command == "discover":
            found = CameraManager.discover(range(0, args.max_index))
            if not found:
                print("No cameras found.")
                return 1
            for info in found:
                print(
                    f"camera {info.index}: {info.width}x{info.height} "
                    f"@ {info.fps:.1f}fps ({info.backend})"
                )
            return 0

        config = CameraConfig(
            camera_index=args.camera,
            width=args.width,
            height=args.height,
            fps=args.fps,
            duration_seconds=args.duration,
            output_dir=args.output_dir,
        )
        manager = CameraManager(config)
        recorder = VideoRecorder(manager)
        result = recorder.record()
        if result.is_success:
            print(f"Saved: {result.output_path}")
            print(
                f"  {result.width}x{result.height} @ "
                f"{result.actual_fps:.1f}fps actual, "
                f"{result.frames_captured} frames, "
                f"{result.actual_duration_seconds:.2f}s, "
                f"codec={result.codec}"
            )
            return 0
        print(f"Recording failed: {result.error}", file=sys.stderr)
        return 1
    except CameraError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
