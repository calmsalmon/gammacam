"""Portability tests: copied vaults unlock anywhere with password only."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from security.models import Argon2idParams
from security.recording_retriever import RecordingRetriever
from security.vault_manager import VaultManager

FAST = Argon2idParams(time_cost=1, memory_cost_kib=8192, parallelism=1)
PASSWORD = "portable vault password"


class TestPortability(unittest.TestCase):
    """A byte-copied vault must work from any directory."""

    def test_copied_vault_unlocks_and_decrypts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_dir = Path(tmp) / "original"
            src_dir.mkdir()
            vault = VaultManager(src_dir)
            vault.create(PASSWORD, argon2id=FAST)
            clip = Path(tmp) / "clip.mp4"
            payload = os.urandom(150_000)
            clip.write_bytes(payload)
            meta = vault.store_recording(clip, duration_seconds=2.0)
            vault.lock()

            # Simulate USB stick / another computer: fresh directory,
            # no other state carried over.
            copied = Path(tmp) / "usb" / "vault_backup"
            copied.parent.mkdir(parents=True)
            shutil.copytree(src_dir, copied)

            reopened = VaultManager(copied)
            reopened.open_with_password(PASSWORD)
            out = Path(tmp) / "elsewhere" / "clip.mp4"
            out.parent.mkdir()
            RecordingRetriever(reopened).decrypt_recording(
                meta.recording_id, out
            )
            self.assertEqual(out.read_bytes(), payload)
            reopened.lock()

    def test_no_machine_identity_in_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp) / "vault"
            vault = VaultManager(vdir)
            vault.create(PASSWORD, argon2id=FAST)
            text = (vdir / "vault_config.json").read_text(encoding="utf-8")
            for forbidden in ("DPAPI", "hostname", "mac", "serial", "user"):
                self.assertNotIn(forbidden, text.lower())
            vault.lock()

    def test_retriever_refuses_overwrite_and_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp) / "vault"
            vault = VaultManager(vdir)
            vault.create(PASSWORD, argon2id=FAST)
            clip = Path(tmp) / "c.mp4"
            clip.write_bytes(b"video" * 1000)
            meta = vault.store_recording(clip)
            retriever = RecordingRetriever(vault)
            existing = Path(tmp) / "exists.mp4"
            existing.write_bytes(b"keep me")
            with self.assertRaises(Exception):
                retriever.decrypt_recording(meta.recording_id, existing)
            self.assertEqual(existing.read_bytes(), b"keep me")
            exports = Path(tmp) / "exports"
            exports.mkdir()
            with self.assertRaises(Exception):
                retriever.decrypt_recording(
                    meta.recording_id,
                    Path(tmp) / "escape.mp4",
                    export_root=exports,
                )
            vault.lock()


if __name__ == "__main__":
    unittest.main()
