"""Unified-platform CLI.

Examples:
    python -m unified ask --vault portable_vault "find recordings from camera 1 yesterday"
    python -m unified ask --vault portable_vault "export recording abc123 to clip.mkv"
    python -m unified ask --vault portable_vault "analyze recording abc123"
    python -m unified ask --vault portable_vault "system health"
    python -m unified upload --vault portable_vault path/to/video.mp4
    python -m unified search --vault portable_vault --camera camera_1

Passwords: prompted with echo disabled, or ``VAULT_PASSWORD`` env.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from unified.exceptions import UnifiedError
from unified.router import RequestRouter
from unified.system import SecuritySystem

__all__ = ["main"]


def _system_for(args: argparse.Namespace) -> SecuritySystem:
    """Build the unified facade for a vault directory.

    Args:
        args: Parsed args with ``vault``.

    Returns:
        SecuritySystem: Ready facade.
    """
    password = os.environ.get("VAULT_PASSWORD")
    if not password:
        from security.password_manager import prompt_password

        password = prompt_password()
    return SecuritySystem(Path(args.vault), password)


def _cmd_ask(args: argparse.Namespace) -> int:
    system = _system_for(args)
    try:
        response = RequestRouter(system).handle(args.request)
        print(response.message)
        for recording_id in response.recording_ids:
            print(f"  {recording_id[:12]}")
        return 0 if response.ok else 1
    finally:
        system.lock()


def _cmd_upload(args: argparse.Namespace) -> int:
    system = _system_for(args)
    try:
        result = system.ingest_upload(Path(args.path))
        if result.success:
            print(f"Ingested: {result.recording_id}")
            print(f"Encrypted: {result.encrypted_path}")
            return 0
        print(f"Ingestion failed: {result.error}", file=sys.stderr)
        return 1
    finally:
        system.lock()


def _cmd_search(args: argparse.Namespace) -> int:
    from storage.models import SearchFilters

    system = _system_for(args)
    try:
        result = system.search(
            SearchFilters(camera_id=args.camera or "")
        )
        for record in result.items:
            print(
                f"{record.recording_id[:12]}  {record.camera_id}  "
                f"{record.timestamp}  {record.file_size} bytes"
            )
        print(f"-- {result.total} match(es)")
        return 0
    finally:
        system.lock()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments.

    Args:
        argv: Argument list; defaults to ``sys.argv[1:]``.

    Returns:
        argparse.Namespace: Parsed options.
    """
    parser = argparse.ArgumentParser(
        prog="unified", description="Unified security platform"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ask = sub.add_parser("ask", help="Ask in natural language")
    p_ask.add_argument("--vault", required=True)
    p_ask.add_argument("request")

    p_upload = sub.add_parser("upload", help="Ingest a user video file")
    p_upload.add_argument("--vault", required=True)
    p_upload.add_argument("path")

    p_search = sub.add_parser("search", help="Search recordings")
    p_search.add_argument("--vault", required=True)
    p_search.add_argument("--camera", default="")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the unified CLI.

    Args:
        argv: Optional argument list (for testing).

    Returns:
        int: Exit code (0 = success).
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = parse_args(argv)
    handlers = {
        "ask": _cmd_ask,
        "upload": _cmd_upload,
        "search": _cmd_search,
    }
    try:
        return int(handlers[args.command](args))
    except UnifiedError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
