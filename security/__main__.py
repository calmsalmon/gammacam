"""Command-line interface for the encrypted video vault.

Commands:
    create      python -m security create --vault portable_vault
    list        python -m security list --vault portable_vault
    record      python -m security record --vault portable_vault
    retrieve    python -m security retrieve --vault portable_vault <id>
    benchmark   python -m security benchmark
    change-password  python -m security change-password --vault portable_vault

Passwords are prompted with echo disabled (``getpass``) and are
never printed, logged, or stored.  For scripted use, set the
``VAULT_PASSWORD`` environment variable (accepted but discouraged:
environment variables are visible to other processes of the user).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from camera.camera_manager import CameraManager
from camera.config import CameraConfig
from camera.video_recorder import VideoRecorder
from security.exceptions import VaultError
from security.password_manager import prompt_password
from security.recording_retriever import RecordingRetriever
from security.vault_manager import VaultManager

__all__ = ["main"]


def _password_from_env_or_prompt(prompt: str = "Master password: ") -> str:
    """Return the vault password from env (if set) or a hidden prompt.

    Args:
        prompt: Prompt text for the interactive path.

    Returns:
        str: The master password.
    """
    env_value = os.environ.get("VAULT_PASSWORD")
    if env_value:
        return env_value
    return prompt_password(prompt)


def _open_vault(vault_dir: Path) -> VaultManager:
    """Open (unlock) a vault, prompting for the password.

    Args:
        vault_dir: Vault directory.

    Returns:
        VaultManager: Unlocked vault with SQLite indexing attached
        (``<vault>/database/recordings.db``), so every finalized
        recording is indexed automatically.
    """
    from storage.database_manager import DatabaseManager
    from storage.recording_indexer import RecordingIndexer

    db = DatabaseManager(vault_dir / "database" / "recordings.db")
    db.initialize()
    indexer = RecordingIndexer(db, vault_dir)
    vault = VaultManager(vault_dir, indexer=indexer)
    vault.open_with_password(_password_from_env_or_prompt())
    return vault


def _cmd_create(args: argparse.Namespace) -> int:
    """Create a vault and optionally save/print a recovery key once."""
    from security.password_manager import prompt_new_password

    vault = VaultManager(Path(args.vault))
    password = (
        os.environ.get("VAULT_PASSWORD")
        or prompt_new_password()
    )
    config, recovery_key = vault.create(
        password, enable_recovery=bool(args.recovery)
    )
    print(f"Vault created: {args.vault} (id {config.vault_id[:12]}…)")
    if recovery_key is not None:
        print("RECOVERY KEY — save this securely, shown only once:")
        print("  " + recovery_key.hex())
        if args.recovery_out:
            Path(args.recovery_out).write_text(
                recovery_key.hex() + "\n", encoding="utf-8"
            )
            print(f"Recovery key written to {args.recovery_out}")
    vault.lock()
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    """List recordings in a vault."""
    vault = _open_vault(Path(args.vault))
    try:
        records = vault.list_recordings()
        if not records:
            print("Vault is empty.")
            return 0
        for record in records:
            print(
                f"{record.recording_id[:12]}  {record.created_at}  "
                f"{record.ciphertext_size} bytes  "
                f"{record.width}x{record.height}  "
                f"{record.duration_seconds:.1f}s"
            )
        return 0
    finally:
        vault.lock()


def _cmd_record(args: argparse.Namespace) -> int:
    """Record from the camera into the vault.

    Default path is plaintext-file-free streaming (FFmpeg → vault
    encryption).  ``--legacy-file`` selects the older
    temp-plaintext-then-encrypt hook workflow (documented tradeoff).
    """
    vault = _open_vault(Path(args.vault))
    try:
        config = CameraConfig(
            camera_index=args.camera,
            width=args.width,
            height=args.height,
            fps=args.fps,
            duration_seconds=args.duration,
        )
        manager = CameraManager(config)
        if args.legacy_file:
            return _record_legacy(vault, manager, args)
        return _record_streaming(vault, manager, args)
    finally:
        vault.lock()


def _record_streaming(vault, manager, args) -> int:  # type: ignore[no-untyped-def]
    """Streaming path: no plaintext file is created at any point."""
    from camera.streaming_recorder import StreamingRecorder

    def _store(chunks, **meta):  # type: ignore[no-untyped-def]
        # Stage unfinalized: commit happens only after FFmpeg exits 0.
        return vault.store_stream(chunks, finalize=False, **meta)

    recorder = StreamingRecorder(
        manager,
        store=_store,
        commit_store=vault.commit_stream,
        discard_store=vault.discard_stream,
    )
    result = recorder.record_streaming(duration_seconds=args.duration)
    if result.is_success:
        print(f"Encrypted (streaming, no plaintext file): {result.encrypted_path}")
        print(
            f"  {result.frames_captured} frames, "
            f"{result.actual_duration_seconds:.2f}s, codec={result.codec}"
        )
        return 0
    print(f"Recording failed: {result.error}", file=sys.stderr)
    return 1


def _record_legacy(vault, manager, args) -> int:  # type: ignore[no-untyped-def]
    """Legacy path: temp plaintext file, then encrypt via hook."""

    def _encrypt_after_record(result):  # type: ignore[no-untyped-def]
        assert result.output_path is not None
        metadata = vault.store_recording(
            result.output_path,
            duration_seconds=result.actual_duration_seconds,
            width=result.width,
            height=result.height,
            fps=result.actual_fps,
            frame_count=result.frames_captured,
            camera_index=result.camera_index,
            codec=result.codec,
        )
        return vault.recording_path(metadata.recording_id)

    recorder = VideoRecorder(manager, on_recorded=_encrypt_after_record)
    result = recorder.record(duration_seconds=args.duration)
    if result.is_success:
        print(f"Recorded: {result.output_path}")
        if result.encrypted_path is not None:
            print(f"Encrypted: {result.encrypted_path}")
        return 0
    print(f"Recording failed: {result.error}", file=sys.stderr)
    return 1


def _cmd_retrieve(args: argparse.Namespace) -> int:
    """Decrypt one recording to a plaintext export file."""
    vault = _open_vault(Path(args.vault))
    try:
        retriever = RecordingRetriever(vault)
        destination = (
            Path(args.destination)
            if args.destination
            else Path.cwd() / f"{args.recording[:12]}.mp4"
        )
        written = retriever.decrypt_recording(
            args.recording, destination, overwrite=bool(args.overwrite)
        )
        print(f"Decrypted: {written}")
        print("Note: this export is plaintext and no longer vault-protected.")
        return 0
    finally:
        vault.lock()


def _cmd_export(args: argparse.Namespace) -> int:
    """Export one recording as a validated playable video file."""
    from security.video_export import ExportStatus, export_recording

    vault = _open_vault(Path(args.vault))
    try:
        destination = (
            Path(args.destination)
            if args.destination
            else Path.cwd() / f"{args.recording[:12]}.mkv"
        )
        result = export_recording(
            vault,
            args.recording,
            destination,
            overwrite=bool(args.overwrite),
        )
        if result.status is ExportStatus.SUCCESS:
            print(f"Exported: {result.destination}")
            print(
                f"  {result.file_size_bytes} bytes, {result.container}, "
                f"{result.width}x{result.height}, {result.duration_seconds:.1f}s"
            )
            print("Note: this export is plaintext and no longer vault-protected.")
            return 0
        print(f"Export failed: {result.error}", file=sys.stderr)
        return 1
    finally:
        vault.lock()


def _cmd_change_password(args: argparse.Namespace) -> int:
    """Change the master password (re-wraps the master key only)."""
    from security.password_manager import prompt_new_password

    vault = _open_vault(Path(args.vault))
    try:
        new_password = (
            os.environ.get("VAULT_NEW_PASSWORD") or prompt_new_password()
        )
        vault.change_password(new_password)
        print("Master password changed.")
        return 0
    finally:
        vault.lock()


def _cmd_benchmark(args: argparse.Namespace) -> int:
    """Measure encrypt/decrypt throughput and vault overhead."""
    import tempfile

    from security.encryption_manager import EncryptionManager

    size_mb = int(args.size_mb)
    data = os.urandom(size_mb * 1024 * 1024)
    manager = EncryptionManager()
    key = b"\x00" * 32
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "plain.bin"
        enc = Path(tmp) / "data.enc"
        dec = Path(tmp) / "back.bin"
        src.write_bytes(data)
        start = time.perf_counter()
        manager.encrypt_file(src, enc, key, "benchvault", "benchrec001")
        enc_s = time.perf_counter() - start
        start = time.perf_counter()
        manager.decrypt_file(enc, dec, key, expected_vault_id="benchvault")
        dec_s = time.perf_counter() - start
        ok = dec.read_bytes() == data
        print(f"size: {size_mb} MiB")
        print(f"encrypt: {enc_s:.2f}s ({size_mb / enc_s:.1f} MiB/s)")
        print(f"decrypt: {dec_s:.2f}s ({size_mb / dec_s:.1f} MiB/s)")
        print(f"overhead: {enc.stat().st_size - len(data)} bytes")
        print(f"roundtrip ok: {ok}")
        return 0 if ok else 1


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments.

    Args:
        argv: Argument list; defaults to ``sys.argv[1:]``.

    Returns:
        argparse.Namespace: Parsed options.
    """
    parser = argparse.ArgumentParser(
        prog="security", description="Portable encrypted video vault"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def _add_vault(p: argparse.ArgumentParser) -> None:
        p.add_argument("--vault", required=True, help="Vault directory")

    p_create = sub.add_parser("create", help="Create a new vault")
    _add_vault(p_create)
    p_create.add_argument(
        "--recovery", action="store_true",
        help="Also generate an owner recovery key (shown once)",
    )
    p_create.add_argument(
        "--recovery-out", default=None,
        help="Optional file to write the recovery key to",
    )

    p_list = sub.add_parser("list", help="List encrypted recordings")
    _add_vault(p_list)

    p_record = sub.add_parser(
        "record", help="Record from camera and encrypt into vault"
    )
    _add_vault(p_record)
    p_record.add_argument("--camera", type=int, default=0)
    p_record.add_argument("--width", type=int, default=1280)
    p_record.add_argument("--height", type=int, default=720)
    p_record.add_argument("--fps", type=float, default=30.0)
    p_record.add_argument("--duration", type=float, default=10.0)
    p_record.add_argument(
        "--legacy-file", action="store_true",
        help="Use temp-plaintext-then-encrypt workflow (default: streaming)",
    )

    p_retrieve = sub.add_parser("retrieve", help="Decrypt one recording")
    _add_vault(p_retrieve)
    p_retrieve.add_argument("recording", help="Recording id (or prefix)")
    p_retrieve.add_argument(
        "--destination", default=None,
        help="Output plaintext path (default: ./<id>.mp4)",
    )
    p_retrieve.add_argument(
        "--overwrite", action="store_true",
        help="Allow replacing an existing destination file",
    )

    p_export = sub.add_parser(
        "export", help="Export a recording as a validated playable video"
    )
    _add_vault(p_export)
    p_export.add_argument("recording", help="Recording id (or prefix)")
    p_export.add_argument(
        "--destination", default=None,
        help="Output path (default: ./<id>.mkv, extension auto-corrected)",
    )
    p_export.add_argument(
        "--overwrite", action="store_true",
        help="Allow replacing an existing destination file",
    )

    p_change = sub.add_parser(
        "change-password", help="Change the master password"
    )
    _add_vault(p_change)

    p_bench = sub.add_parser("benchmark", help="Measure vault throughput")
    p_bench.add_argument("--size-mb", type=int, default=32)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the vault CLI.

    Args:
        argv: Optional argument list (for testing).

    Returns:
        int: Exit code (0 = success).
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = parse_args(argv)
    handlers = {
        "create": _cmd_create,
        "list": _cmd_list,
        "record": _cmd_record,
        "retrieve": _cmd_retrieve,
        "export": _cmd_export,
        "change-password": _cmd_change_password,
        "benchmark": _cmd_benchmark,
    }
    try:
        return int(handlers[args.command](args))
    except VaultError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
