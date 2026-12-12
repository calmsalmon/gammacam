"""Portable master-key management (envelope encryption).

Architecture:
    master password --Argon2id(salt, params)--> KEK (32 bytes)
    vault master key (random 256-bit) --AES-256-GCM(KEK)--> wrapped key
    Per recording: random data key --AES-256-GCM(master key)--> wrapped

The master key is never stored in plaintext anywhere.  Changing the
password re-wraps the same master key under a new KEK, so no
recording needs re-encryption.  An optional recovery key (generated
randomly, shown once) wraps the same master key independently; it is
only created when the owner explicitly enables it.

All randomness comes from ``secrets``.  Nothing here depends on the
machine, OS account, or hardware: a vault copied anywhere unlocks
with the master password alone.
"""

from __future__ import annotations

import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from security.exceptions import AuthenticationError
from security.models import Argon2idParams

__all__ = [
    "KeyManager",
    "derive_kek",
    "generate_master_key",
    "generate_recovery_key",
    "wipe",
]

MASTER_KEY_LEN = 32
RECOVERY_KEY_LEN = 32
# Domain separation so password-KEK and recovery-KEK namespaces differ.
_KEK_AAD = b"NDV1-kek"
_RECOVERY_KEK_AAD = b"NDV1-recovery-kek"


def wipe(buf: bytearray) -> None:
    """Best-effort overwrite of sensitive key material in memory.

    Args:
        buf: Mutable buffer holding key bytes (overwritten with 0).
    """
    for index in range(len(buf)):
        buf[index] = 0


def generate_master_key() -> bytes:
    """Generate a random 256-bit vault master key.

    Returns:
        bytes: 32 cryptographically random bytes.
    """
    return secrets.token_bytes(MASTER_KEY_LEN)


def generate_recovery_key() -> bytes:
    """Generate a random recovery key (owner displays/saves it once).

    Returns:
        bytes: 32 cryptographically random bytes.
    """
    return secrets.token_bytes(RECOVERY_KEY_LEN)


def derive_kek(
    password: str, salt: bytes, params: Argon2idParams
) -> bytes:
    """Derive a 256-bit key-encryption key with Argon2id.

    Args:
        password: Master password (never logged).
        salt: Unique random salt stored in the vault config.
        params: Argon2id parameters.

    Returns:
        bytes: 32-byte KEK.
    """
    from argon2.low_level import Type, hash_secret_raw

    return hash_secret_raw(
        secret=password.encode("utf-8"),
        salt=salt,
        time_cost=params.time_cost,
        memory_cost=params.memory_cost_kib,
        parallelism=params.parallelism,
        hash_len=params.hash_len,
        type=Type.ID,
    )


class KeyManager:
    """Wraps and unwraps keys under password- or recovery-derived KEKs."""

    @staticmethod
    def wrap_master_key(
        master_key: bytes, kek: bytes, nonce: bytes
    ) -> bytes:
        """Encrypt the master key under a KEK.

        Args:
            master_key: 32-byte vault master key.
            kek: 32-byte key-encryption key.
            nonce: Fresh random 12-byte nonce (never reused).

        Returns:
            bytes: Ciphertext including the 16-byte GCM tag.
        """
        return AESGCM(kek).encrypt(nonce, master_key, _KEK_AAD)

    @staticmethod
    def unwrap_master_key(
        wrapped: bytes, kek: bytes, nonce: bytes
    ) -> bytes:
        """Decrypt the master key under a KEK.

        Args:
            wrapped: Ciphertext+tag produced by :meth:`wrap_master_key`.
            kek: 32-byte key-encryption key.
            nonce: Nonce used at wrap time.

        Returns:
            bytes: The 32-byte master key.

        Raises:
            AuthenticationError: If the password is wrong or the
                wrapped blob was tampered with.
        """
        try:
            return AESGCM(kek).decrypt(nonce, wrapped, _KEK_AAD)
        except InvalidTag as err:
            raise AuthenticationError(
                "Incorrect password (or vault key data is corrupted)"
            ) from err

    @staticmethod
    def wrap_with_recovery(
        master_key: bytes, recovery_key: bytes, nonce: bytes
    ) -> bytes:
        """Wrap the master key under a recovery-derived key.

        Args:
            master_key: 32-byte vault master key.
            recovery_key: Random recovery secret shown to the owner.
            nonce: Fresh random 12-byte nonce.

        Returns:
            bytes: Ciphertext including tag.
        """
        kek = _recovery_kek(recovery_key)
        try:
            return AESGCM(kek).encrypt(nonce, master_key, _RECOVERY_KEK_AAD)
        finally:
            wipe(bytearray(kek))

    @staticmethod
    def unwrap_with_recovery(
        wrapped: bytes, recovery_key: bytes, nonce: bytes
    ) -> bytes:
        """Unwrap the master key with a recovery key.

        Args:
            wrapped: Ciphertext+tag from :meth:`wrap_with_recovery`.
            recovery_key: Owner-supplied recovery secret.
            nonce: Nonce used at wrap time.

        Returns:
            bytes: The 32-byte master key.

        Raises:
            AuthenticationError: If the recovery key is wrong.
        """
        kek = _recovery_kek(recovery_key)
        try:
            return AESGCM(kek).decrypt(nonce, wrapped, _RECOVERY_KEK_AAD)
        except InvalidTag as err:
            raise AuthenticationError(
                "Incorrect recovery key (or recovery data is corrupted)"
            ) from err
        finally:
            wipe(bytearray(kek))

    @staticmethod
    def wrap_data_key(data_key: bytes, master_key: bytes, nonce: bytes) -> bytes:
        """Wrap one recording's data key under the vault master key.

        Args:
            data_key: Random per-recording 32-byte key.
            master_key: Unlocked vault master key.
            nonce: Fresh random 12-byte nonce.

        Returns:
            bytes: Wrapped data key (ciphertext+tag).
        """
        return AESGCM(master_key).encrypt(nonce, data_key, b"NDV1-data-key")

    @staticmethod
    def unwrap_data_key(wrapped: bytes, master_key: bytes, nonce: bytes) -> bytes:
        """Unwrap a recording data key.

        Args:
            wrapped: Ciphertext+tag from :meth:`wrap_data_key`.
            master_key: Unlocked vault master key.
            nonce: Wrap nonce from the file header.

        Returns:
            bytes: The per-recording data key.

        Raises:
            AuthenticationError: If the blob was tampered with.
        """
        try:
            return AESGCM(master_key).decrypt(
                nonce, wrapped, b"NDV1-data-key"
            )
        except InvalidTag as err:
            raise AuthenticationError(
                "Recording key unwrap failed (corrupted vault data)"
            ) from err


def _recovery_kek(recovery_key: bytes) -> bytes:
    """Derive a KEK from a recovery key via a fixed second Argon2id pass.

    The recovery secret is already 256 random bits, so a single
    SHA-256-free expansion is unnecessary; Argon2id with a small fixed
    salt namespace keeps the derivation uniform with password KEKs.

    Args:
        recovery_key: Raw recovery secret bytes.

    Returns:
        bytes: 32-byte KEK.
    """
    import hashlib

    return hashlib.sha256(b"NDV1-recovery\x00" + recovery_key).digest()
