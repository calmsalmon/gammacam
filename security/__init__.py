"""Portable, cross-platform, owner-controlled encrypted video vault.

Importing this package never prompts for a password, opens a vault,
or touches the camera.  The main application depends only on this
public interface:

- :class:`VaultManager` — create/open/lock/store/list
- :class:`RecordingRetriever` — verified decryption/export
- :class:`EncryptionManager` — streaming chunk encryption
- :class:`KeyManager` — Argon2id envelope key management
- Password helpers in :mod:`security.password_manager`

Crypto design: AES-256-GCM authenticated encryption, random
per-recording data keys wrapped under a random vault master key,
master key wrapped under an Argon2id-derived KEK.  Nothing is bound
to the machine, OS account, or hardware; the vault unlocks with the
master password alone, fully offline.
"""

from __future__ import annotations

from security.encryption_manager import EncryptionManager
from security.exceptions import (
    AuthenticationError,
    ConfigurationError,
    IntegrityError,
    PasswordPolicyError,
    VaultError,
    VaultLockedError,
    VaultNotFoundError,
)
from security.key_manager import KeyManager
from security.models import (
    Argon2idParams,
    RecordingMetadata,
    VaultConfigData,
)
from security.recording_retriever import RecordingRetriever
from security.vault_manager import VaultManager
from security.video_export import (
    ExportResult,
    ExportStatus,
    export_recording,
)

__all__ = [
    "Argon2idParams",
    "AuthenticationError",
    "ConfigurationError",
    "EncryptionManager",
    "ExportResult",
    "ExportStatus",
    "export_recording",
    "IntegrityError",
    "KeyManager",
    "PasswordPolicyError",
    "RecordingMetadata",
    "RecordingRetriever",
    "VaultConfigData",
    "VaultError",
    "VaultLockedError",
    "VaultManager",
    "VaultNotFoundError",
]
