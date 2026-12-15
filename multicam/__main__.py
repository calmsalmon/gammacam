"""Multi-camera CLI: registry, streaming, concurrent recording.

Examples:
    python -m multicam add --vault portable_vault --device usb:0
    python -m multicam add --vault portable_vault --device sim:porch --transport simulated
    python -m multicam cameras --vault portable_vault
    python -m multicam record --vault portable_vault --camera camera_0 --duration 10
    python -m multicam record-all --vault portable_vault --duration 10
    python -m multicam search --vault portable_vault --camera camera_1
    python -m multicam export --vault portable_vault <recording> --destination clip.mkv

Passwords: prompted with echo disabled, or ``VAULT_PASSWORD`` env.
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
from pathlib import Path

from multicam.exceptions import MultiCamError
from multicam.models import TransportKind
from multicam.registry import CameraRegistry
from multicam.stream_manager import StreamManager
from multicam.transport import SimulatedTransport, UsbTransport

__all__ = ["main"]


def _registry_for(vault_dir: Path) -> CameraRegistry:
    return CameraRegistry(vault_dir / "cameras.json")


def _build_manager(args: argparse.Namespace) -> tuple[StreamManager, CameraRegistry, object]:
    """Wire registry + per-camera vaults + indexer + transport.

    Args:
        args: Parsed CLI args (needs ``vault``).

    Returns:
        tuple: (manager, registry, password) — password kept off the
            manager; vaults are unlocked lazily via the factory using
            the env/prompt value captured here.
    """
    from security.password_manager import prompt_password
    from security.vault_manager import VaultManager
    from storage.database_manager import DatabaseManager
    from storage.recording_indexer import RecordingIndexer

    import os

    vault_dir = Path(args.vault)
    password = os.environ.get("VAULT_PASSWORD") or prompt_password()
    db = DatabaseManager(vault_dir / "database" / "recordings.db")
    db.initialize()
    indexer = RecordingIndexer(db, vault_dir)

    def vault_factory(camera_id: str) -> VaultManager:
        vault = VaultManager(vault_dir, indexer=indexer)
        vault.open_with_password(password)
        return vault

    transport_kind = TransportKind(args.transport or "simulated")
    transport: object = (
        SimulatedTransport() if transport_kind is TransportKind.SIMULATED
        else UsbTransport()
    )
    registry = _registry_for(vault_dir)
    manager = StreamManager(registry, vault_factory, transport)
    return manager, registry, db


def _cmd_add(args: argparse.Namespace) -> int:
    registry = _registry_for(Path(args.vault))
    descriptor = registry.register_strict(
        args.device,
        name=args.name or args.device,
        transport=TransportKind(args.transport),
    )
    print(f"Registered {descriptor.camera_id} ({descriptor.device_key}, {args.transport})")
    return 0


def _cmd_cameras(args: argparse.Namespace) -> int:
    registry = _registry_for(Path(args.vault))
    cameras = registry.all_cameras()
    if not cameras:
        print("No cameras registered. Add one: python -m multicam add ...")
        return 0
    for d in cameras:
        print(f"{d.camera_id}  {d.device_key}  {d.transport}  {d.name}")
    return 0


def _cmd_record(args: argparse.Namespace) -> int:
    manager, _registry, db = _build_manager(args)
    try:
        manager.start_camera(args.camera)
        result = manager.record(args.camera, duration_seconds=args.duration)
        manager.stop_camera(args.camera)
        if result.success:
            print(f"Recorded {result.camera_id}: {result.encrypted_path}")
            return 0
        print(f"Recording failed: {result.error}", file=sys.stderr)
        return 1
    finally:
        manager.stop_all()
        db.close()


def _cmd_record_all(args: argparse.Namespace) -> int:
    manager, registry, db = _build_manager(args)
    results: dict[str, object] = {}
    try:
        manager.start_all()
        threads = []

        def _run(camera_id: str) -> None:
            results[camera_id] = manager.record(
                camera_id, duration_seconds=args.duration
            )

        for descriptor in registry.all_cameras():
            thread = threading.Thread(
                target=_run, args=(descriptor.camera_id,),
                name=f"record-{descriptor.camera_id}", daemon=True,
            )
            thread.start()
            threads.append(thread)
        for thread in threads:
            thread.join()
        failures = 0
        for camera_id, result in sorted(results.items()):
            if result.success:  # type: ignore[attr-defined]
                print(f"{camera_id}: {result.encrypted_path}")  # type: ignore[attr-defined]
            else:
                failures += 1
                print(f"{camera_id}: FAILED {result.error}", file=sys.stderr)  # type: ignore[attr-defined]
        return 1 if failures else 0
    finally:
        manager.stop_all()
        db.close()


def _cmd_status(args: argparse.Namespace) -> int:
    manager, registry, db = _build_manager(args)
    try:
        for descriptor in registry.all_cameras():
            health = manager.health(descriptor.camera_id)
            print(
                f"{health.camera_id}: {health.connection_state} "
                f"({health.stream_state}), frames={health.frames_received}, "
                f"dropped={health.frames_dropped}, "
                f"recordings={health.recordings_completed}"
            )
        return 0
    finally:
        db.close()


def _cmd_search(args: argparse.Namespace) -> int:
    from storage.models import SearchFilters
    from storage.recording_search import RecordingSearch

    vault_dir = Path(args.vault)
    from storage.database_manager import DatabaseManager

    db = DatabaseManager(vault_dir / "database" / "recordings.db")
    db.initialize()
    try:
        result = RecordingSearch(db).search(
            SearchFilters(camera_id=args.camera or ""),
            sort=args.sort,
        )
        for record in result.items:
            print(
                f"{record.recording_id[:12]}  {record.camera_id}  "
                f"{record.timestamp}  {record.file_size} bytes"
            )
        print(f"-- {result.total} match(es)")
        return 0
    finally:
        db.close()


def _cmd_export(args: argparse.Namespace) -> int:
    from security.video_export import ExportStatus, export_recording

    manager, _registry, db = _build_manager(args)
    try:
        vault = manager._vault_for(args.camera or "camera_0")  # noqa: SLF001
        result = export_recording(
            vault, args.recording, Path(args.destination),
            overwrite=bool(args.overwrite),
        )
        if result.status is ExportStatus.SUCCESS:
            print(f"Exported: {result.destination} ({result.container})")
            return 0
        print(f"Export failed: {result.error}", file=sys.stderr)
        return 1
    finally:
        db.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments.

    Args:
        argv: Argument list; defaults to ``sys.argv[1:]``.

    Returns:
        argparse.Namespace: Parsed options.
    """
    parser = argparse.ArgumentParser(
        prog="multicam", description="Multi-camera streaming & recording"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def _vault(p: argparse.ArgumentParser) -> None:
        p.add_argument("--vault", required=True, help="Vault directory")

    p_add = sub.add_parser("add", help="Register a camera device")
    _vault(p_add)
    p_add.add_argument("--device", required=True, help="Device key (usb:0, sim:porch...)")
    p_add.add_argument("--name", default="")
    p_add.add_argument(
        "--transport", default="simulated",
        choices=["simulated", "usb", "bluetooth_bridge"],
    )

    p_cams = sub.add_parser("cameras", help="List registered cameras")
    _vault(p_cams)

    p_record = sub.add_parser("record", help="Record one camera")
    _vault(p_record)
    p_record.add_argument("--camera", required=True)
    p_record.add_argument("--duration", type=float, default=10.0)
    p_record.add_argument("--transport", default="simulated", choices=["simulated", "usb"])

    p_all = sub.add_parser("record-all", help="Record all registered cameras concurrently")
    _vault(p_all)
    p_all.add_argument("--duration", type=float, default=10.0)
    p_all.add_argument("--transport", default="simulated", choices=["simulated", "usb"])

    p_status = sub.add_parser("status", help="Show stream health")
    _vault(p_status)
    p_status.add_argument("--transport", default="simulated", choices=["simulated", "usb"])

    p_search = sub.add_parser("search", help="Search recordings (optionally per camera)")
    _vault(p_search)
    p_search.add_argument("--camera", default="")
    p_search.add_argument("--sort", default="newest")

    p_export = sub.add_parser("export", help="Export a recording (any camera)")
    _vault(p_export)
    p_export.add_argument("recording")
    p_export.add_argument("--camera", default="")
    p_export.add_argument("--destination", required=True)
    p_export.add_argument("--overwrite", action="store_true")
    p_export.add_argument("--transport", default="simulated", choices=["simulated", "usb"])
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the multi-camera CLI.

    Args:
        argv: Optional argument list (for testing).

    Returns:
        int: Exit code (0 = success).
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = parse_args(argv)
    handlers = {
        "add": _cmd_add,
        "cameras": _cmd_cameras,
        "record": _cmd_record,
        "record-all": _cmd_record_all,
        "status": _cmd_status,
        "search": _cmd_search,
        "export": _cmd_export,
    }
    try:
        return int(handlers[args.command](args))
    except MultiCamError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
