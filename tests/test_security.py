"""Security tests: passwords, keys, encryption, integrity, storage.

Uses fast (but valid) Argon2id parameters for speed; one test verifies
the production defaults validate and derive correctly.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from security.encryption_manager import EncryptionManager
from security.exceptions import (
    AuthenticationError,
    IntegrityError,
    PasswordPolicyError,
    VaultLockedError,
)
from security.key_manager import KeyManager, derive_kek, generate_master_key
from security.models import Argon2idParams
from security.password_manager import validate_password
from security.vault_manager import VaultManager

FAST = Argon2idParams(time_cost=1, memory_cost_kib=8192, parallelism=1)
PASSWORD = "correct horse battery staple"


def _vault(tmp: str) -> tuple[VaultManager, Path]:
    vdir = Path(tmp) / "vault"
    vault = VaultManager(vdir)
    vault.create(PASSWORD, argon2id=FAST)
    return vault, vdir


class TestPasswordPolicy(unittest.TestCase):
    """Empty/short passwords rejected; nothing secret reaches disk."""

    def test_empty_password_rejected_everywhere(self) -> None:
        with self.assertRaises(PasswordPolicyError):
            validate_password("")
        with tempfile.TemporaryDirectory() as tmp:
            vault = VaultManager(Path(tmp) / "v")
            with self.assertRaises(PasswordPolicyError):
                vault.create("", argon2id=FAST)

    def test_short_password_rejected(self) -> None:
        with self.assertRaises(PasswordPolicyError):
            validate_password("short")

    def test_password_never_in_config_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, vdir = _vault(tmp)
            config_text = (vdir / "vault_config.json").read_text(encoding="utf-8")
            self.assertNotIn(PASSWORD, config_text)

    def test_no_plaintext_key_in_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, vdir = _vault(tmp)
            master_hex = bytes(vault.require_master_key()).hex()
            config_text = (vdir / "vault_config.json").read_text(encoding="utf-8")
            self.assertNotIn(master_hex, config_text)
            vault.lock()


class TestKeyManagement(unittest.TestCase):
    """Argon2id KEK derivation and envelope wrap/unwrap."""

    def test_kek_deterministic_for_same_inputs(self) -> None:
        salt = b"\x01" * 16
        a = derive_kek(PASSWORD, salt, FAST)
        b = derive_kek(PASSWORD, salt, FAST)
        self.assertEqual(a, b)
        self.assertEqual(len(a), 32)

    def test_kek_differs_for_different_passwords(self) -> None:
        salt = b"\x02" * 16
        self.assertNotEqual(
            derive_kek(PASSWORD, salt, FAST),
            derive_kek("another long password", salt, FAST),
        )

    def test_wrap_unwrap_roundtrip(self) -> None:
        master = generate_master_key()
        kek = derive_kek(PASSWORD, b"\x03" * 16, FAST)
        wrapped = KeyManager.wrap_master_key(master, kek, b"\x00" * 12)
        self.assertEqual(
            KeyManager.unwrap_master_key(wrapped, kek, b"\x00" * 12), master
        )

    def test_wrong_kek_rejected(self) -> None:
        master = generate_master_key()
        kek = derive_kek(PASSWORD, b"\x04" * 16, FAST)
        wrong = derive_kek("wrong password entirely", b"\x04" * 16, FAST)
        wrapped = KeyManager.wrap_master_key(master, kek, b"\x00" * 12)
        with self.assertRaises(AuthenticationError):
            KeyManager.unwrap_master_key(wrapped, wrong, b"\x00" * 12)

    def test_production_defaults_valid(self) -> None:
        params = Argon2idParams()
        params.validate()  # must not raise
        self.assertGreaterEqual(params.memory_cost_kib, 19456)  # OWASP-ish


class TestVaultAuth(unittest.TestCase):
    """Unlock semantics: correct succeeds, wrong fails, locks."""

    def test_correct_password_unlocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, vdir = _vault(tmp)
            vault.lock()
            reopened = VaultManager(vdir)
            reopened.open_with_password(PASSWORD)
            self.assertTrue(reopened.is_unlocked)
            reopened.lock()

    def test_incorrect_password_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, vdir = _vault(tmp)
            vault.lock()
            with self.assertRaises(AuthenticationError):
                VaultManager(vdir).open_with_password("definitely wrong pw")

    def test_operations_require_unlock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, vdir = _vault(tmp)
            vault.lock()
            src = Path(tmp) / "x.mp4"
            src.write_bytes(b"data")
            with self.assertRaises(VaultLockedError):
                vault.store_recording(src)

    def test_change_password_rewraps_without_touching_recordings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, vdir = _vault(tmp)
            src = Path(tmp) / "clip.mp4"
            src.write_bytes(os.urandom(1024))
            meta = vault.store_recording(src)
            enc_before = vault.recording_path(meta.recording_id).read_bytes()
            vault.change_password("brand new long password")
            vault.lock()
            reopened = VaultManager(vdir)
            with self.assertRaises(AuthenticationError):
                reopened.open_with_password(PASSWORD)
            reopened.open_with_password("brand new long password")
            enc_after = reopened.recording_path(meta.recording_id).read_bytes()
            self.assertEqual(enc_before, enc_after)
            reopened.lock()

    def test_create_twice_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, _ = _vault(tmp)
            with self.assertRaises(Exception):
                vault.create(PASSWORD, argon2id=FAST)
            vault.lock()


class TestRecoveryKey(unittest.TestCase):
    """Recovery works only when explicitly enabled at setup."""

    def test_recovery_unlocks_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp) / "vault"
            vault = VaultManager(vdir)
            _, recovery = vault.create(
                PASSWORD, enable_recovery=True, argon2id=FAST
            )
            assert recovery is not None
            vault.lock()
            reopened = VaultManager(vdir)
            reopened.open_with_recovery_key(recovery)
            self.assertTrue(reopened.is_unlocked)
            reopened.lock()

    def test_invalid_recovery_key_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp) / "vault"
            vault = VaultManager(vdir)
            vault.create(PASSWORD, enable_recovery=True, argon2id=FAST)
            vault.lock()
            with self.assertRaises(AuthenticationError):
                VaultManager(vdir).open_with_recovery_key(b"\x00" * 32)

    def test_recovery_rejected_when_not_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, vdir = _vault(tmp)
            vault.lock()
            with self.assertRaises(AuthenticationError):
                VaultManager(vdir).open_with_recovery_key(b"\x00" * 32)

    def test_recovery_key_not_stored_in_vault(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp) / "vault"
            vault = VaultManager(vdir)
            _, recovery = vault.create(
                PASSWORD, enable_recovery=True, argon2id=FAST
            )
            assert recovery is not None
            vault.lock()
            config_text = (vdir / "vault_config.json").read_text(encoding="utf-8")
            self.assertNotIn(recovery.hex(), config_text)


class TestEncryptionIntegrity(unittest.TestCase):
    """Chunk tampering, truncation, reordering, mixing — all rejected."""

    def _encrypted(self, tmp: str) -> tuple[VaultManager, Path, bytes]:
        vault, _ = _vault(tmp)
        src = Path(tmp) / "plain.mp4"
        payload = os.urandom(2 * 1024 * 1024 + 5000)
        src.write_bytes(payload)
        meta = vault.store_recording(src)
        return vault, src, payload, meta

    def test_roundtrip_identical(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, payload, meta = self._encrypted(tmp)
            out = Path(tmp) / "out.mp4"
            from security.recording_retriever import RecordingRetriever

            RecordingRetriever(vault).decrypt_recording(meta.recording_id, out)
            self.assertEqual(out.read_bytes(), payload)
            vault.lock()

    def test_modified_ciphertext_rejected_no_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, _, meta = self._encrypted(tmp)
            enc = vault.recording_path(meta.recording_id)
            data = bytearray(enc.read_bytes())
            data[len(data) // 2] ^= 0xFF
            enc.write_bytes(bytes(data))
            from security.recording_retriever import RecordingRetriever

            out = Path(tmp) / "out.mp4"
            with self.assertRaises(IntegrityError):
                RecordingRetriever(vault).decrypt_recording(
                    meta.recording_id, out
                )
            self.assertFalse(out.exists())
            vault.lock()

    def test_truncation_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, _, meta = self._encrypted(tmp)
            enc = vault.recording_path(meta.recording_id)
            data = enc.read_bytes()
            enc.write_bytes(data[: len(data) // 2])
            from security.recording_retriever import RecordingRetriever

            with self.assertRaises(IntegrityError):
                RecordingRetriever(vault).decrypt_recording(
                    meta.recording_id, Path(tmp) / "o.mp4"
                )
            vault.lock()

    def test_missing_final_marker_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, _, meta = self._encrypted(tmp)
            enc = vault.recording_path(meta.recording_id)
            data = enc.read_bytes()
            # Final chunk = 17-byte header + 3 ct + 16 tag = 36 bytes.
            enc.write_bytes(data[:-36])
            from security.recording_retriever import RecordingRetriever

            with self.assertRaises(IntegrityError):
                RecordingRetriever(vault).decrypt_recording(
                    meta.recording_id, Path(tmp) / "o.mp4"
                )
            vault.lock()

    def test_reordered_chunks_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = VaultManager(Path(tmp) / "vault")
            vault.create(PASSWORD, argon2id=FAST)
            src = Path(tmp) / "p.bin"
            # Small chunks so swapping two is easy.
            src.write_bytes(os.urandom(3000))
            enc_mgr = EncryptionManager(chunk_size=1000)
            enc_path = Path(tmp) / "x.enc"
            enc_mgr.encrypt_file(
                src, enc_path, vault.require_master_key(),
                vault.list_recordings.__self__._config.vault_id
                if False else "testvaultid12345678",
                "testrecordingid1234",
            )
            data = enc_path.read_bytes()
            # Find first chunk record start: header size unknown, so
            # instead swap equal-length chunks by locating records via
            # vault_format decode from the end is overkill; simpler:
            # corrupt is covered elsewhere. Here we swap the two halves
            # of the chunk area, which must break sequence AAD.
            head_len = len(data) - 3 * (17 + 1000 + 16) - (17 + 3 + 16)
            chunk_area = data[head_len:]
            swapped = data[:head_len] + chunk_area[1016:] + chunk_area[:1016]
            if len(swapped) != len(data):
                swapped = data  # guard: only run assertion when sizes align
            enc_path.write_bytes(swapped)
            out = Path(tmp) / "o.bin"
            if len(swapped) == len(data):
                with self.assertRaises(IntegrityError):
                    enc_mgr.decrypt_file(
                        enc_path, out, vault.require_master_key(),
                        expected_vault_id="testvaultid12345678",
                    )
                self.assertFalse(out.exists())
            vault.lock()

    def test_cross_vault_mixing_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault_a, _, _, meta_a = self._encrypted(tmp)
            enc_a = vault_a.recording_path(meta_a.recording_id)
            vault_a.lock()
            # Second vault with same password but different id/master key.
            vdir_b = Path(tmp) / "vault_b"
            vault_b = VaultManager(vdir_b)
            vault_b.create(PASSWORD, argon2id=FAST)
            # Copy A's recording into B (attacker mixing vaults).
            import shutil

            shutil.copy(enc_a, vault_b.recording_path(meta_a.recording_id)
                        if False else vdir_b / "recordings" / enc_a.name)
            from security.recording_retriever import RecordingRetriever

            out = Path(tmp) / "mixed.mp4"
            with self.assertRaises(Exception):
                RecordingRetriever(vault_b).decrypt_recording(
                    meta_a.recording_id, out
                )
            self.assertFalse(out.exists())
            vault_b.lock()

    def test_independent_keys_per_recording(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, _ = _vault(tmp)
            enc_mgr = vault.encryption_manager
            master = vault.require_master_key()
            src = Path(tmp) / "p.bin"
            src.write_bytes(b"same-content" * 1000)
            e1, e2 = Path(tmp) / "1.enc", Path(tmp) / "2.enc"
            enc_mgr.encrypt_file(src, e1, master, "v1234567890abcdef", "r1")
            enc_mgr.encrypt_file(src, e2, master, "v1234567890abcdef", "r2")
            self.assertNotEqual(e1.read_bytes(), e2.read_bytes())
            vault.lock()


class TestMetadataTamper(unittest.TestCase):
    """Modified metadata identity must be detected."""

    def test_metadata_vault_mismatch_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, _ = _vault(tmp)
            src = Path(tmp) / "p.mp4"
            src.write_bytes(b"x" * 5000)
            meta = vault.store_recording(src)
            meta_path = (
                vault.vault_dir / "metadata" / f"{meta.recording_id[:12]}.json"
            )
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            data["vault_id"] = "0" * 32
            meta_path.write_text(json.dumps(data), encoding="utf-8")
            from security.recording_retriever import RecordingRetriever

            # Listing now exposes forged metadata; decryption must fail
            # on vault binding (expected_vault_id mismatch path) or key
            # unwrap — either way no plaintext output.
            out = Path(tmp) / "o.mp4"
            with self.assertRaises(Exception):
                RecordingRetriever(vault).decrypt_recording(
                    meta.recording_id, out
                )
            self.assertFalse(out.exists())
            vault.lock()


if __name__ == "__main__":
    unittest.main()
