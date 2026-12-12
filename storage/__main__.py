"""Command-line interface for the recording index.

Commands (all metadata-only unless ``play`` is used):
    init      python -m storage init --vault portable_vault
    list      python -m storage list --vault portable_vault
    search    python -m storage search --vault portable_vault [filters...]
    tags      python -m storage tags --vault portable_vault
    tag       python -m storage tag --vault portable_vault <id> <tag>
    untag     python -m storage untag --vault portable_vault <id> <tag>
    play      python -m storage play --vault portable_vault <id>
    recover   python -m storage recover --vault portable_vault

``play`` requires the master password (prompted, echo-disabled) and
decrypts progressively in memory — no plaintext file is created.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from storage.database_manager import DatabaseManager
from storage.exceptions import StorageError
from storage.models import SearchFilters
from storage.playback_manager import PlaybackManager
from storage.recording_indexer import RecordingIndexer
from storage.recording_search import RecordingSearch
from storage.tag_manager import TagManager

__all__ = ["main"]


def _db_for(vault_dir: Path) -> DatabaseManager:
    """Open (and migrate if needed) the vault index database.

    Args:
        vault_dir: Vault root.

    Returns:
        DatabaseManager: Initialized manager.
    """
    db = DatabaseManager(vault_dir / "database" / "recordings.db")
    db.initialize()
    return db


def _cmd_init(args: argparse.Namespace) -> int:
    db = _db_for(Path(args.vault))
    print(f"Index ready: {db.db_path} (schema v{db.schema_version})")
    db.close()
    return 0


def _format_record(record: object) -> str:
    tags = ",".join(record.tags) or "-"  # type: ignore[attr-defined]
    return (
        f"{record.recording_id[:12]}  {record.timestamp}  "
        f"{record.camera_id}  {record.file_size} bytes  "
        f"{record.duration_seconds:.1f}s  [{tags}]"
    )  # type: ignore[attr-defined]


def _cmd_list(args: argparse.Namespace) -> int:
    db = _db_for(Path(args.vault))
    try:
        result = RecordingSearch(db).search(
            page=args.page, page_size=args.page_size,
            sort="newest" if not args.oldest else "oldest",
        )
        for record in result.items:
            print(_format_record(record))
        print(f"-- {result.total} recording(s), page {result.page}")
        return 0
    finally:
        db.close()


def _cmd_search(args: argparse.Namespace) -> int:
    db = _db_for(Path(args.vault))
    try:
        filters = SearchFilters(
            recording_id_contains=args.id_contains or "",
            date_from=args.date_from or "",
            date_to=args.date_to or "",
            camera_id=args.camera or "",
            event_type=args.event_type or "",
            tags=tuple(args.tag or ()),
            min_duration=args.min_duration,
            max_duration=args.max_duration,
            min_file_size=args.min_size,
            max_file_size=args.max_size,
        )
        result = RecordingSearch(db).search(
            filters, sort=args.sort, page=args.page, page_size=args.page_size
        )
        for record in result.items:
            print(_format_record(record))
        print(f"-- {result.total} match(es)")
        return 0
    finally:
        db.close()


def _cmd_tags(args: argparse.Namespace) -> int:
    db = _db_for(Path(args.vault))
    try:
        tags = TagManager(db).list_tags()
        print("\n".join(tags) if tags else "(no tags)")
        return 0
    finally:
        db.close()


def _cmd_tag(args: argparse.Namespace) -> int:
    db = _db_for(Path(args.vault))
    try:
        TagManager(db).add_tag(args.recording, args.tag)
        print(f"Tagged {args.recording[:12]} with {args.tag!r}")
        return 0
    finally:
        db.close()


def _cmd_untag(args: argparse.Namespace) -> int:
    db = _db_for(Path(args.vault))
    try:
        removed = TagManager(db).remove_tag(args.recording, args.tag)
        print("Removed" if removed else "Tag was not attached")
        return 0
    finally:
        db.close()


def _cmd_recover(args: argparse.Namespace) -> int:
    db = _db_for(Path(args.vault))
    try:
        report = RecordingIndexer(db, Path(args.vault)).recover()
        if report.is_clean:
            print("Vault and index agree; nothing to repair.")
            return 0
        for name in report.orphaned_files:
            print(f"orphaned file: {name}")
        for name in report.missing_files:
            print(f"missing file for indexed id: {name[:12]}")
        for name in report.invalid_metadata:
            print(f"invalid/missing metadata: {name}")
        return 1
    finally:
        db.close()


def _cmd_play(args: argparse.Namespace) -> int:
    from security.password_manager import prompt_password
    from security.vault_manager import VaultManager

    vault_dir = Path(args.vault)
    db = _db_for(vault_dir)
    vault = VaultManager(vault_dir)
    try:
        vault.open_with_password(prompt_password())
        player = PlaybackManager(vault, db)
        player.play(args.recording)
        final = player.wait()
        print(
            f"Playback {final.message}: {final.frames_shown} frames, "
            f"{final.authenticated_chunks} chunks verified"
        )
        return 0 if "fail" not in final.message else 1
    finally:
        vault.lock()
        db.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments.

    Args:
        argv: Argument list; defaults to ``sys.argv[1:]``.

    Returns:
        argparse.Namespace: Parsed options.
    """
    parser = argparse.ArgumentParser(
        prog="storage", description="Recording index, tags, search, playback"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def _vault(p: argparse.ArgumentParser) -> None:
        p.add_argument("--vault", required=True, help="Vault directory")

    p_init = sub.add_parser("init", help="Initialize/migrate the index DB")
    _vault(p_init)

    p_list = sub.add_parser("list", help="List indexed recordings")
    _vault(p_list)
    p_list.add_argument("--page", type=int, default=1)
    p_list.add_argument("--page-size", type=int, default=50)
    p_list.add_argument("--oldest", action="store_true")

    p_search = sub.add_parser("search", help="Search by filters")
    _vault(p_search)
    p_search.add_argument("--id-contains", default="")
    p_search.add_argument("--date-from", default="")
    p_search.add_argument("--date-to", default="")
    p_search.add_argument("--camera", default="")
    p_search.add_argument("--event-type", default="")
    p_search.add_argument("--tag", action="append", default=[])
    p_search.add_argument("--min-duration", type=float, default=None)
    p_search.add_argument("--max-duration", type=float, default=None)
    p_search.add_argument("--min-size", type=int, default=None)
    p_search.add_argument("--max-size", type=int, default=None)
    p_search.add_argument(
        "--sort", default="newest",
        choices=["newest", "oldest", "shortest", "longest", "smallest", "largest"],
    )
    p_search.add_argument("--page", type=int, default=1)
    p_search.add_argument("--page-size", type=int, default=50)

    p_tags = sub.add_parser("tags", help="List all tags")
    _vault(p_tags)

    p_tag = sub.add_parser("tag", help="Attach a tag to a recording")
    _vault(p_tag)
    p_tag.add_argument("recording")
    p_tag.add_argument("tag")

    p_untag = sub.add_parser("untag", help="Detach a tag from a recording")
    _vault(p_untag)
    p_untag.add_argument("recording")
    p_untag.add_argument("tag")

    p_recover = sub.add_parser("recover", help="Reconcile vault and index")
    _vault(p_recover)

    p_play = sub.add_parser(
        "play", help="Play a recording from encrypted storage (in memory)"
    )
    _vault(p_play)
    p_play.add_argument("recording")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the storage CLI.

    Args:
        argv: Optional argument list (for testing).

    Returns:
        int: Exit code (0 = success).
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = parse_args(argv)
    handlers = {
        "init": _cmd_init,
        "list": _cmd_list,
        "search": _cmd_search,
        "tags": _cmd_tags,
        "tag": _cmd_tag,
        "untag": _cmd_untag,
        "recover": _cmd_recover,
        "play": _cmd_play,
    }
    try:
        return int(handlers[args.command](args))
    except StorageError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
