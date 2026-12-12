"""Security/vault exception hierarchy.

Every failure in the vault layer derives from :class:`VaultError` so
callers can catch one base type while still distinguishing wrong
passwords from tampered ciphertext or invalid paths.
"""

from __future__ import annotations

__all__ = [
    "AuthenticationError",
    "ConfigurationError",
    "IntegrityError",
    "PasswordPolicyError",
    "VaultError",
    "VaultLockedError",
    "VaultNotFoundError",
]


class VaultError(RuntimeError):
    """Base exception for all vault/security failures."""


class ConfigurationError(VaultError):
    """Raised when vault configuration is invalid or corrupted."""


class PasswordPolicyError(VaultError, ValueError):
    """Raised when a proposed master password is too weak."""


class AuthenticationError(VaultError):
    """Raised when a password or recovery key fails to unlock the
    vault (wrong credential or tampered key-wrap data)."""


class VaultLockedError(VaultError):
    """Raised when an operation requires an unlocked vault."""


class VaultNotFoundError(VaultError):
    """Raised when a vault directory or recording does not exist."""


class IntegrityError(VaultError):
    """Raised when ciphertext, chunk ordering, metadata, or the
    completion marker fails authentication.  Such recordings are
    rejected outright — never partially decrypted into an output.
    """
