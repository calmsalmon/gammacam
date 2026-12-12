"""Portable encrypted vault: creation, locking, and record storage.

A vault is a plain directory that can be copied anywhere::

    vault_config.json      (wrapped master key + KDF params, no secrets)
    recordings/*.enc       (per-recording AES-GCM chunk streams)
    metadata/*.json        (authenticated sidecars)
    temporary/             (scratch, safe to delete)

Unlocking derives a KEK from the master password with Argon2id and
unwraps the master key.  The vault auto-locks after a configurable
inactivity period.  Nothing depends on the host machine, OS account,
or hardware, so a copied vault opens with the password alone.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path

from security.encryption_manager import EncryptionManager
from security.exceptions import (
    AuthenticationError,
    ConfigurationError,
    VaultLockedError,
    VaultNotFoundError,
)
from security.key_manager import KeyManager, derive_kek, generate_master_key
from security.models import (
    Argon2idParams,
    RecordingMetadata,
    VaultConfigData,
    vault_config_path,
)

__all__ = ["VaultManager"]

logger = logging.getLogger(__name__)

CONFIG_NAME = "vault_config.json"
RECORDINGS_DIR = "recordings"
METADATA_DIR = "metadata"
TEMP_DIR = "temporary"


class VaultManager:
    """Owns one vault directory and its unlocked key material.

    Args:
        vault_dir: Vault root directory.
        chunk_size: Plaintext bytes per encrypted chunk.
        inactivity_lock_seconds: Auto-lock after this many idle
            seconds (0 disables auto-lock).
    """

    def __init__(
        self,
        vault_dir: Path,
        chunk_size: int = 1024 * 1024,
        inactivity_lock_seconds: float = 300.0,
        indexer: object | None = None,
    ) -> None:
        """Initialize the vault manager.

        Args:
            vault_dir: Vault root directory.
            chunk_size: Plaintext bytes per encrypted chunk.
            inactivity_lock_seconds: Auto-lock after this many idle
                seconds (0 disables auto-lock).
            indexer: Optional object with
                ``index_recording(metadata)`` (see
                ``storage.RecordingIndexer``).  When set, every
                *finalized* recording is indexed automatically.
                Indexing failure is logged, never allowed to lose
                the recording itself.
        """
        self._dir = Path(vault_dir)
        self._encryption = EncryptionManager(chunk_size=chunk_size)
        self._inactivity_lock = float(inactivity_lock_seconds)
        self._indexer = indexer
        self._lock = threading.RLock()
        self._master_key: bytearray | None = None
        self._config: VaultConfigData | None = None
        self._last_activity = 0.0

    # -- Properties ---------------------------------------------------------------

    @property
    def vault_dir(self) -> Path:
        """Return the vault root directory."""
        return self._dir

    @property
    def is_unlocked(self) -> bool:
        """Return True when the master key is currently in memory."""
        with self._lock:
            return self._master_key is not None and not self._is_expired()

    @property
    def is_created(self) -> bool:
        """Return True when a vault config exists in the directory."""
        return vault_config_path(self._dir).exists()

    @property
    def encryption_manager(self) -> EncryptionManager:
        """Return the streaming encryption engine."""
        return self._encryption

    # -- Creation ------------------------------------------------------------------

    def create(
        self,
        password: str,
        enable_recovery: bool = False,
        argon2id: Argon2idParams | None = None,
    ) -> tuple[VaultConfigData, bytes | None]:
        """Create a new vault in ``self._dir`` (must not exist yet).

        Args:
            password: New master password (validated for empty/short
                by the caller via the password manager policy; length
                is enforced here too).
            enable_recovery: Wrap the master key under a freshly
                generated recovery key as well.  The recovery key is
                returned ONCE for the owner to save; it is never
                stored in the vault.
            argon2id: KDF parameters (defaults to the documented
                profile).

        Returns:
            tuple[VaultConfigData, bytes | None]: The written config
                and the recovery key when enabled (``None`` otherwise).

        Raises:
            ConfigurationError: If a vault already exists here.
            PasswordPolicyError: If the password is empty/too short.
        """
        from security.password_manager import validate_password

        validate_password(password)
        params = argon2id or Argon2idParams()
        params.validate()
        with self._lock:
            if self.is_created:
                raise ConfigurationError(
                    f"A vault already exists at {self._dir}; "
                    "open it instead of creating a new one"
                )
            self._ensure_layout()

            vault_id = uuid.uuid4().hex
            master_key = generate_master_key()
            salt = secrets.token_bytes(params.salt_len)
            kek = derive_kek(password, salt, params)
            nonce = secrets.token_bytes(12)
            wrapped = KeyManager.wrap_master_key(master_key, bytes(kek), nonce)

            recovery_key: bytes | None = None
            recovery_nonce_hex = ""
            recovery_wrapped_hex = ""
            if enable_recovery:
                from security.key_manager import generate_recovery_key

                recovery_key = generate_recovery_key()
                recovery_nonce = secrets.token_bytes(12)
                recovery_wrapped = KeyManager.wrap_with_recovery(
                    master_key, recovery_key, recovery_nonce
                )
                recovery_nonce_hex = recovery_nonce.hex()
                recovery_wrapped_hex = recovery_wrapped.hex()

            config = VaultConfigData(
                vault_id=vault_id,
                format_version=1,
                argon2id=params,
                salt_hex=salt.hex(),
                wrap_nonce_hex=nonce.hex(),
                wrapped_master_key_hex=wrapped.hex(),
                recovery_enabled=enable_recovery,
                recovery_wrap_nonce_hex=recovery_nonce_hex,
                wrapped_master_key_recovery_hex=recovery_wrapped_hex,
            )
            self._write_config(config)
            self._config = config
            self._master_key = bytearray(master_key)
            self._touch()
            logger.info("Vault created at %s (id %s…)", self._dir, vault_id[:8])
            return config, recovery_key

    # -- Open / lock -----------------------------------------------------------------

    def open_with_password(self, password: str) -> None:
        """Unlock the vault with the master password.

        Args:
            password: Master password.

        Raises:
            VaultNotFoundError: If no vault exists in the directory.
            AuthenticationError: If the password is wrong (or the
                key-wrap data is corrupted).
        """
        with self._lock:
            config = self._load_config()
            kek = derive_kek(
                password, bytes.fromhex(config.salt_hex), config.argon2id
            )
            master = KeyManager.unwrap_master_key(
                bytes.fromhex(config.wrapped_master_key_hex),
                bytes(kek),
                bytes.fromhex(config.wrap_nonce_hex),
            )
            self._config = config
            self._master_key = bytearray(master)
            self._touch()
            logger.info("Vault unlocked")

    def open_with_recovery_key(self, recovery_key: bytes) -> None:
        """Unlock the vault with an owner-held recovery key.

        Args:
            recovery_key: Raw recovery secret bytes from setup.

        Raises:
            VaultNotFoundError: If no vault exists here.
            AuthenticationError: If recovery is disabled or the key
                is wrong.
        """
        with self._lock:
            config = self._load_config()
            if not config.recovery_enabled:
                raise AuthenticationError(
                    "Recovery is not enabled for this vault"
                )
            master = KeyManager.unwrap_with_recovery(
                bytes.fromhex(config.wrapped_master_key_recovery_hex),
                recovery_key,
                bytes.fromhex(config.recovery_wrap_nonce_hex),
            )
            self._config = config
            self._master_key = bytearray(master)
            self._touch()
            logger.info("Vault unlocked with recovery key")

    def change_password(self, new_password: str) -> None:
        """Re-wrap the master key under a new master password.

        Only the small key-wrap block changes; recordings are not
        re-encrypted.

        Args:
            new_password: Replacement master password.

        Raises:
            VaultLockedError: If the vault is not unlocked.
        """
        from security.password_manager import validate_password

        validate_password(new_password)
        with self._lock:
            self._require_unlocked()
            assert self._config is not None and self._master_key is not None
            params = self._config.argon2id
            salt = secrets.token_bytes(params.salt_len)
            kek = derive_kek(new_password, salt, params)
            nonce = secrets.token_bytes(12)
            wrapped = KeyManager.wrap_master_key(
                bytes(self._master_key), bytes(kek), nonce
            )
            updated = VaultConfigData(
                vault_id=self._config.vault_id,
                format_version=self._config.format_version,
                argon2id=params,
                salt_hex=salt.hex(),
                wrap_nonce_hex=nonce.hex(),
                wrapped_master_key_hex=wrapped.hex(),
                recovery_enabled=self._config.recovery_enabled,
                recovery_wrap_nonce_hex=(
                    self._config.recovery_wrap_nonce_hex
                ),
                wrapped_master_key_recovery_hex=(
                    self._config.wrapped_master_key_recovery_hex
                ),
                created_at=self._config.created_at,
            )
            self._write_config(updated)
            self._config = updated
            self._touch()
            logger.info("Master password changed (key re-wrapped)")

    def lock(self) -> None:
        """Forget the master key from memory."""
        with self._lock:
            if self._master_key is not None:
                for i in range(len(self._master_key)):
                    self._master_key[i] = 0
                self._master_key = None
            logger.info("Vault locked")

    def touch(self) -> None:
        """Reset the inactivity timer (call before vault operations)."""
        with self._lock:
            self._touch()

    # -- Recording storage ---------------------------------------------------------

    def store_recording(
        self,
        source: Path,
        duration_seconds: float = 0.0,
        width: int = 0,
        height: int = 0,
        fps: float = 0.0,
        frame_count: int = 0,
        camera_index: int = 0,
        codec: str = "",
    ) -> RecordingMetadata:
        """Encrypt a plaintext recording into the vault.

        Args:
            source: Plaintext video file (camera output).
            duration_seconds: Clip duration, when known.
            width: Frame width, when known.
            height: Frame height, when known.
            fps: Frame rate, when known.
            frame_count: Captured frames, when known.
            camera_index: Originating camera index.
            codec: Container codec fourcc.

        Returns:
            RecordingMetadata: Authenticated metadata written.

        Raises:
            VaultLockedError: If the vault is locked.
        """
        config, master_key = self._snapshot_key()
        recording_id = uuid.uuid4().hex
        enc_name = f"recording_{recording_id[:12]}.enc"
        destination = self._dir / RECORDINGS_DIR / enc_name
        with self._lock:
            self._ensure_layout()
        chunk_count, plaintext_size = self._encryption.encrypt_file(
            Path(source),
            destination,
            master_key,
            config.vault_id,
            recording_id,
        )
        metadata = RecordingMetadata(
            recording_id=recording_id,
            vault_id=config.vault_id,
            created_at=datetime.now(timezone.utc).isoformat(),
            duration_seconds=float(duration_seconds),
            width=int(width),
            height=int(height),
            fps=float(fps),
            plaintext_size=plaintext_size,
            ciphertext_size=destination.stat().st_size,
            chunk_count=chunk_count,
            frame_count=int(frame_count),
            camera_index=int(camera_index),
            codec=codec,
        )
        with self._lock:
            self._write_metadata(metadata)
            self._index(metadata)
            self._touch()
        return metadata

    def store_stream(
        self,
        chunks: Iterable[bytes],
        duration_seconds: float = 0.0,
        width: int = 0,
        height: int = 0,
        fps: float = 0.0,
        frame_count: int = 0,
        camera_index: int = 0,
        codec: str = "",
        container: str = "matroska",
        metadata_provider: Callable[[], dict[str, object]] | None = None,
        finalize: bool = True,
    ) -> RecordingMetadata:
        """Encrypt a byte stream (no plaintext file) into the vault.

        Used by the streaming camera recorder: encoded video bytes
        flow producer → encryption → ``.enc`` file with no plaintext
        intermediate anywhere.

        Args:
            chunks: Iterable of encoded-video byte blocks.
            duration_seconds: Clip duration, when known.
            width: Frame width, when known.
            height: Frame height, when known.
            fps: Measured capture rate, when known.
            frame_count: Captured frames, when known.
            camera_index: Originating camera index.
            codec: Encoder codec name (e.g. ``"libx264"``).
            container: Container format (``"matroska"`` default).

        Returns:
            RecordingMetadata: Authenticated metadata written.

        Raises:
            VaultLockedError: If the vault is locked.
            IntegrityError: If the stream is empty.
        """
        # Snapshot key+config, then encrypt WITHOUT holding the vault
        # lock: concurrent recording sessions (multi-camera) must not
        # serialize behind one long stream consumption.
        config, master_key = self._snapshot_key()
        recording_id = uuid.uuid4().hex
        enc_name = f"recording_{recording_id[:12]}.enc"
        # Unfinalized streams stage in temporary/ as .enc.part so a
        # failed/interrupted recording never looks like a vault entry.
        subdir = RECORDINGS_DIR if finalize else TEMP_DIR
        suffix = ".enc" if finalize else ".enc.part"
        destination = self._dir / subdir / (enc_name[:-4] + suffix)
        with self._lock:
            self._ensure_layout()
        chunk_count, plaintext_size = self._encryption.encrypt_stream(
            chunks,
            destination,
            master_key,
            config.vault_id,
            recording_id,
        )
        # Late metadata (duration/fps/frames) is only known once
        # the producer finishes; the recorder supplies it here.
        if metadata_provider is not None:
            provided = metadata_provider()
            duration_seconds = float(
                provided.get("duration_seconds", duration_seconds) or 0.0
            )
            fps = float(provided.get("fps", fps) or 0.0)
            frame_count = int(provided.get("frame_count", frame_count) or 0)
        metadata = RecordingMetadata(
            recording_id=recording_id,
            vault_id=config.vault_id,
            created_at=datetime.now(timezone.utc).isoformat(),
            duration_seconds=float(duration_seconds),
            width=int(width),
            height=int(height),
            fps=float(fps),
            plaintext_size=plaintext_size,
            ciphertext_size=destination.stat().st_size,
            chunk_count=chunk_count,
            frame_count=int(frame_count),
            camera_index=int(camera_index),
            codec=codec or container,
        )
        with self._lock:
            self._require_unlocked()
            if finalize:
                self._write_metadata(metadata)
                self._index(metadata)
            self._touch()
        return metadata

    def commit_stream(self, metadata: RecordingMetadata) -> Path:
        """Finalize a staged (``finalize=False``) stream recording.

        Moves the ``.enc.part`` staging file into ``recordings/`` and
        writes its metadata sidecar, making it listable/retrievable.

        Args:
            metadata: Metadata returned by the unfinalized store.

        Returns:
            Path: Final ``.enc`` path in ``recordings/``.
        """
        with self._lock:
            short = metadata.recording_id[:12]
            part = self._dir / TEMP_DIR / f"recording_{short}.enc.part"
            if not part.exists():
                raise VaultNotFoundError(
                    f"Staged recording {short} not found; cannot commit"
                )
            destination = self._dir / RECORDINGS_DIR / f"recording_{short}.enc"
            part.replace(destination)
            self._write_metadata(metadata)
            self._index(metadata)
            self._touch()
            return destination

    def discard_stream(self, metadata: RecordingMetadata) -> None:
        """Delete a staged (``finalize=False``) stream recording.

        Args:
            metadata: Metadata returned by the unfinalized store.
        """
        short = metadata.recording_id[:12]
        part = self._dir / TEMP_DIR / f"recording_{short}.enc.part"
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass

    def _snapshot_key(self) -> tuple[VaultConfigData, bytes]:
        """Copy the master key + config under lock for unlocked use.

        Encryption then proceeds without holding the vault lock, so
        concurrent sessions (e.g. multiple cameras) do not serialize
        behind one another.  A later ``lock()`` cannot corrupt an
        in-flight snapshot (it is an independent ``bytes`` copy).

        Returns:
            tuple[VaultConfigData, bytes]: Config and key copy.

        Raises:
            VaultLockedError: If locked or idle-expired.
        """
        with self._lock:
            self._require_unlocked()
            assert self._config is not None and self._master_key is not None
            return self._config, bytes(self._master_key)

    def _index(self, metadata: RecordingMetadata) -> None:
        """Index a finalized recording when an indexer is configured.

        Indexing failure is logged and swallowed: the encrypted
        recording on disk is the source of truth and remains valid;
        ``storage recover`` can re-index it later.

        Args:
            metadata: Finalized recording metadata.
        """
        if self._indexer is None:
            return
        try:
            self._indexer.index_recording(metadata)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - never lose a recording to indexing
            logger.exception(
                "Indexing failed for %s; recording kept, run recover",
                metadata.recording_id[:12],
            )

    def _write_metadata(self, metadata: RecordingMetadata) -> None:
        """Write the metadata sidecar JSON for a recording.

        Args:
            metadata: Metadata to persist.
        """
        meta_path = (
            self._dir / METADATA_DIR / f"{metadata.recording_id[:12]}.json"
        )
        meta_path.write_text(
            json.dumps(metadata.to_dict(), indent=2),
            encoding="utf-8",
        )

    def list_recordings(self) -> list[RecordingMetadata]:
        """List metadata for every stored recording.

        Returns:
            list[RecordingMetadata]: Sorted by creation time.
        """
        meta_dir = self._dir / METADATA_DIR
        if not meta_dir.is_dir():
            return []
        records: list[RecordingMetadata] = []
        for path in sorted(meta_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                records.append(RecordingMetadata.from_dict(data))
            except (ValueError, json.JSONDecodeError) as err:
                logger.warning("Skipping unreadable metadata %s: %s", path, err)
        records.sort(key=lambda r: r.created_at)
        return records

    def recording_path(self, recording_id: str) -> Path:
        """Resolve the ``.enc`` path for a recording id.

        Args:
            recording_id: Full or short (12-char) recording id.

        Returns:
            Path: Encrypted file path.

        Raises:
            VaultNotFoundError: If the recording is not in the vault.
        """
        recordings = self._dir / RECORDINGS_DIR
        candidates = sorted(recordings.glob("recording_*.enc"))
        for path in candidates:
            if path.name.startswith(f"recording_{recording_id[:12]}"):
                return path
        raise VaultNotFoundError(
            f"No recording matching {recording_id!r} in this vault"
        )

    # -- Retriever support -----------------------------------------------------------

    def require_master_key(self) -> bytes:
        """Return a copy of the master key if unlocked.

        Returns:
            bytes: 32-byte master key (caller must not persist it).

        Raises:
            VaultLockedError: If locked or idle-expired.
        """
        with self._lock:
            self._require_unlocked()
            assert self._master_key is not None
            self._touch()
            return bytes(self._master_key)

    # -- Internals ---------------------------------------------------------------------

    def _ensure_layout(self) -> None:
        """Create vault subdirectories when missing."""
        for name in (RECORDINGS_DIR, METADATA_DIR, TEMP_DIR):
            (self._dir / name).mkdir(parents=True, exist_ok=True)

    def _load_config(self) -> VaultConfigData:
        """Load and validate ``vault_config.json``.

        Returns:
            VaultConfigData: Parsed configuration.

        Raises:
            VaultNotFoundError: If the config file is absent.
            ConfigurationError: If it is malformed.
        """
        path = vault_config_path(self._dir)
        if not path.exists():
            raise VaultNotFoundError(
                f"No vault found at {self._dir} (missing {CONFIG_NAME})"
            )
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as err:
            raise ConfigurationError(
                f"Unreadable vault config at {path}: {err}"
            ) from err
        return VaultConfigData.from_dict(data)

    def _write_config(self, config: VaultConfigData) -> None:
        """Atomically write the vault configuration.

        Args:
            config: Configuration to persist.
        """
        self._ensure_layout()
        path = vault_config_path(self._dir)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(config.to_dict(), indent=2), encoding="utf-8"
        )
        tmp.replace(path)

    def _touch(self) -> None:
        """Record activity time for the inactivity lock."""
        self._last_activity = time.monotonic()

    def _is_expired(self) -> bool:
        """Return True when the inactivity window has elapsed."""
        if self._inactivity_lock <= 0:
            return False
        return (time.monotonic() - self._last_activity) > self._inactivity_lock

    def _require_unlocked(self) -> None:
        """Raise when locked or idle-expired (auto-locking then).

        Raises:
            VaultLockedError: If no master key is held, or the
                inactivity window elapsed.
        """
        if self._master_key is None:
            raise VaultLockedError("Vault is locked; unlock it first")
        if self._is_expired():
            self.lock()
            raise VaultLockedError(
                "Vault auto-locked after inactivity"
            )
