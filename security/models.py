"""Structured models for vault configuration and recording metadata.

No model in this module ever holds a plaintext password.  Key
material is handled as ``bytes`` inside the key manager and cleared
from memory when practical; nothing secret is serialized here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

__all__ = [
    "Argon2idParams",
    "RecordingMetadata",
    "VaultConfigData",
]


@dataclass(frozen=True, slots=True)
class Argon2idParams:
    """Argon2id parameters stored (non-secret) in the vault config.

    Defaults follow the OWASP password-storage cheat sheet minimums
    for Argon2id (memory >= 19 MiB, iterations >= 2, parallelism >= 1);
    64 MiB / 3 iterations is a common desktop profile.  Parameters
    are stored per-vault so they can be raised later without breaking
    existing vaults.
    """

    time_cost: int = 3
    memory_cost_kib: int = 65536
    parallelism: int = 1
    hash_len: int = 32
    salt_len: int = 16

    def validate(self) -> None:
        """Raise ValueError when parameters are dangerously weak."""
        if self.time_cost < 1 or self.memory_cost_kib < 8192:
            raise ValueError(
                "Argon2id parameters too weak: require time_cost >= 1 "
                "and memory_cost_kib >= 8192 (8 MiB)"
            )
        if self.hash_len < 16 or self.salt_len < 8:
            raise ValueError("Argon2id hash_len/salt_len too small")


@dataclass(frozen=True, slots=True)
class VaultConfigData:
    """Serialized ``vault_config.json`` content.

    Attributes:
        vault_id: Random 128-bit identifier (hex).  Bound into every
            recording's authenticated data so files from different
            vaults cannot be silently mixed.
        format_version: Vault format version (currently 1).
        argon2id: Key-derivation parameters (non-secret).
        salt_hex: Argon2id salt for the master password.
        wrap_nonce_hex: AES-GCM nonce used to wrap the master key.
        wrapped_master_key_hex: AES-GCM(master key) under the KEK.
        recovery_enabled: Whether a recovery key slot exists.
        recovery_wrap_nonce_hex: Nonce for the recovery wrap, if any.
        wrapped_master_key_recovery_hex: Master key wrapped under a
            key derived from the recovery key, if enabled.
        created_at: ISO-8601 creation timestamp (informational).
    """

    vault_id: str
    format_version: int
    argon2id: Argon2idParams
    salt_hex: str
    wrap_nonce_hex: str
    wrapped_master_key_hex: str
    recovery_enabled: bool = False
    recovery_wrap_nonce_hex: str = ""
    wrapped_master_key_recovery_hex: str = ""
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> dict[str, object]:
        """Serialize to the JSON representation stored on disk."""
        return {
            "vault_id": self.vault_id,
            "format_version": self.format_version,
            "argon2id": {
                "time_cost": self.argon2id.time_cost,
                "memory_cost_kib": self.argon2id.memory_cost_kib,
                "parallelism": self.argon2id.parallelism,
                "hash_len": self.argon2id.hash_len,
                "salt_len": self.argon2id.salt_len,
            },
            "salt_hex": self.salt_hex,
            "wrap_nonce_hex": self.wrap_nonce_hex,
            "wrapped_master_key_hex": self.wrapped_master_key_hex,
            "recovery_enabled": self.recovery_enabled,
            "recovery_wrap_nonce_hex": self.recovery_wrap_nonce_hex,
            "wrapped_master_key_recovery_hex": (
                self.wrapped_master_key_recovery_hex
            ),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> VaultConfigData:
        """Deserialize and validate vault config JSON.

        Args:
            data: Parsed JSON object.

        Returns:
            VaultConfigData: Validated configuration.

        Raises:
            ConfigurationError: If required fields are missing or the
                format version is unsupported.
        """
        from security.exceptions import ConfigurationError

        required = (
            "vault_id", "format_version", "argon2id", "salt_hex",
            "wrap_nonce_hex", "wrapped_master_key_hex",
        )
        missing = [key for key in required if key not in data]
        if missing:
            raise ConfigurationError(
                f"Vault config missing fields: {', '.join(missing)}"
            )
        version = int(str(data["format_version"]))  # type: ignore[arg-type]
        if version != 1:
            raise ConfigurationError(
                f"Unsupported vault format version: {version}"
            )
        params_raw = data["argon2id"]
        if not isinstance(params_raw, dict):
            raise ConfigurationError("Vault config argon2id must be an object")
        params = Argon2idParams(
            time_cost=int(params_raw.get("time_cost", 3)),
            memory_cost_kib=int(params_raw.get("memory_cost_kib", 65536)),
            parallelism=int(params_raw.get("parallelism", 1)),
            hash_len=int(params_raw.get("hash_len", 32)),
            salt_len=int(params_raw.get("salt_len", 16)),
        )
        params.validate()
        return cls(
            vault_id=str(data["vault_id"]),
            format_version=version,
            argon2id=params,
            salt_hex=str(data["salt_hex"]),
            wrap_nonce_hex=str(data["wrap_nonce_hex"]),
            wrapped_master_key_hex=str(data["wrapped_master_key_hex"]),
            recovery_enabled=bool(data.get("recovery_enabled", False)),
            recovery_wrap_nonce_hex=str(
                data.get("recovery_wrap_nonce_hex", "")
            ),
            wrapped_master_key_recovery_hex=str(
                data.get("wrapped_master_key_recovery_hex", "")
            ),
            created_at=str(data.get("created_at", "")),
        )


@dataclass(frozen=True, slots=True)
class RecordingMetadata:
    """Authenticated metadata sidecar for one encrypted recording.

    Only non-secret fields are stored.  Security-sensitive fields
    (recording id, vault id, sizes, chunk count) are additionally
    bound into the ciphertext's authenticated data, so tampering
    with this JSON is detected at decrypt time.

    Attributes:
        recording_id: UUID4 hex identifying the recording.
        vault_id: Originating vault identifier.
        created_at: ISO-8601 capture timestamp.
        duration_seconds: Video duration, when known.
        width: Frame width, when known.
        height: Frame height, when known.
        fps: Frame rate, when known.
        plaintext_size: Original file size in bytes.
        ciphertext_size: Encrypted file size in bytes.
        chunk_count: Number of encrypted chunks (excl. final marker).
        frame_count: Captured frame count, when known.
        camera_index: Originating camera index, when known.
        codec: Container codec fourcc, when known.
    """

    recording_id: str
    vault_id: str
    created_at: str
    duration_seconds: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    plaintext_size: int = 0
    ciphertext_size: int = 0
    chunk_count: int = 0
    frame_count: int = 0
    camera_index: int = 0
    codec: str = ""

    def to_dict(self) -> dict[str, object]:
        """Serialize to the JSON sidecar representation."""
        return {
            "recording_id": self.recording_id,
            "vault_id": self.vault_id,
            "created_at": self.created_at,
            "duration_seconds": self.duration_seconds,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "plaintext_size": self.plaintext_size,
            "ciphertext_size": self.ciphertext_size,
            "chunk_count": self.chunk_count,
            "frame_count": self.frame_count,
            "camera_index": self.camera_index,
            "codec": self.codec,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> RecordingMetadata:
        """Deserialize a metadata sidecar.

        Args:
            data: Parsed JSON object.

        Returns:
            RecordingMetadata: The metadata.

        Raises:
            ValueError: If required identity fields are missing.
        """
        if "recording_id" not in data or "vault_id" not in data:
            raise ValueError(
                "Metadata missing recording_id/vault_id"
            )
        return cls(
            recording_id=str(data["recording_id"]),
            vault_id=str(data["vault_id"]),
            created_at=str(data.get("created_at", "")),
            duration_seconds=float(data.get("duration_seconds", 0.0) or 0.0),
            width=int(data.get("width", 0) or 0),
            height=int(data.get("height", 0) or 0),
            fps=float(data.get("fps", 0.0) or 0.0),
            plaintext_size=int(data.get("plaintext_size", 0) or 0),
            ciphertext_size=int(data.get("ciphertext_size", 0) or 0),
            chunk_count=int(data.get("chunk_count", 0) or 0),
            frame_count=int(data.get("frame_count", 0) or 0),
            camera_index=int(data.get("camera_index", 0) or 0),
            codec=str(data.get("codec", "")),
        )


def vault_config_path(vault_dir: Path) -> Path:
    """Return the path of the vault configuration file."""
    return Path(vault_dir) / "vault_config.json"
