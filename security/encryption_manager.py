"""Streaming per-recording encryption and verified decryption.

Each recording gets a fresh random 256-bit data key, wrapped under
the vault master key.  File data is encrypted in independent
AES-256-GCM chunks (default 1 MiB) with a unique random nonce each;
the chunk sequence number, recording id, vault id, and final-marker
flag are bound into the AAD, so reordering, truncation, insertion,
or cross-vault mixing all fail authentication.

Neither direction loads a whole file into memory: both stream
through fixed-size buffers.  Output is written to a temporary file
in the destination directory and atomically renamed into place only
after every chunk (and the final marker) verified, so a failure
never leaves an apparently valid recording/export behind.
"""

from __future__ import annotations

import logging
import secrets
import tempfile
from collections.abc import Iterable, Iterator
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from security.exceptions import IntegrityError
from security.key_manager import KeyManager
from security.vault_format import (
    CHUNK_NONCE_LEN,
    DEFAULT_CHUNK_SIZE,
    FINAL_MARKER_PLAINTEXT,
    FileHeader,
    build_aad,
    encode_chunk,
    parse_header,
    write_header,
)

__all__ = ["EncryptionManager"]

logger = logging.getLogger(__name__)


class EncryptionManager:
    """Encrypts and decrypts recording files in a streaming fashion.

    Args:
        chunk_size: Plaintext bytes per chunk (default 1 MiB).
    """

    def __init__(self, chunk_size: int = DEFAULT_CHUNK_SIZE) -> None:
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive")
        self._chunk_size = int(chunk_size)

    @property
    def chunk_size(self) -> int:
        """Return the configured plaintext chunk size."""
        return self._chunk_size

    # -- Encryption -----------------------------------------------------------

    def encrypt_file(
        self,
        source: Path,
        destination: Path,
        master_key: bytes,
        vault_id: str,
        recording_id: str,
    ) -> tuple[int, int]:
        """Encrypt ``source`` into ``destination`` (streaming).

        Writes to a temporary file in the destination directory and
        atomically replaces the destination only on full success.

        Args:
            source: Plaintext recording to encrypt.
            destination: ``.enc`` output path.
            master_key: Unlocked vault master key (32 bytes).
            vault_id: Owning vault identifier.
            recording_id: Unique recording identifier.

        Returns:
            tuple[int, int]: ``(chunk_count, plaintext_size)``.

        Raises:
            FileNotFoundError: If the source does not exist.
            IntegrityError: If the source is empty.
        """
        source = Path(source)
        destination = Path(destination)
        if not source.exists():
            raise FileNotFoundError(f"Source recording not found: {source}")
        plaintext_size = source.stat().st_size
        if plaintext_size == 0:
            raise IntegrityError(f"Refusing to encrypt empty file: {source}")

        def _file_chunks() -> Iterator[bytes]:
            with source.open("rb") as src:
                while chunk := src.read(self._chunk_size):
                    yield chunk

        chunk_count, _ = self._encrypt_iterable(
            _file_chunks(), destination, master_key, vault_id, recording_id
        )
        logger.info(
            "Encrypted %s -> %s (%d chunks, %d bytes plaintext)",
            source.name, destination.name, chunk_count, plaintext_size,
        )
        return chunk_count, plaintext_size

    def encrypt_stream(
        self,
        chunks: Iterable[bytes],
        destination: Path,
        master_key: bytes,
        vault_id: str,
        recording_id: str,
    ) -> tuple[int, int]:
        """Encrypt an iterable of plaintext byte chunks (streaming).

        This is the plaintext-file-free path: encoded video bytes
        (e.g. from an FFmpeg subprocess stdout) are fed straight into
        authenticated chunk encryption.  The on-disk format is
        byte-identical to :meth:`encrypt_file` output, so recordings
        are interchangeable and old vaults remain readable.

        Chunks are re-buffered internally to the configured chunk
        size, so memory stays bounded regardless of the producer's
        chunk sizes.  Any exception from the producer aborts the
        encryption, deletes the temporary file, and propagates.

        Args:
            chunks: Iterable of plaintext byte blocks (any sizes).
            destination: ``.enc`` output path.
            master_key: Unlocked vault master key (32 bytes).
            vault_id: Owning vault identifier.
            recording_id: Unique recording identifier.

        Returns:
            tuple[int, int]: ``(chunk_count, plaintext_size)``.

        Raises:
            IntegrityError: If the stream yields no data.
        """
        destination = Path(destination)
        chunk_count, plaintext_size = self._encrypt_iterable(
            chunks, destination, master_key, vault_id, recording_id
        )
        if plaintext_size == 0:
            raise IntegrityError("Refusing to encrypt an empty stream")
        logger.info(
            "Encrypted stream -> %s (%d chunks, %d bytes plaintext)",
            destination.name, chunk_count, plaintext_size,
        )
        return chunk_count, plaintext_size

    def _encrypt_iterable(
        self,
        chunks: Iterable[bytes],
        destination: Path,
        master_key: bytes,
        vault_id: str,
        recording_id: str,
    ) -> tuple[int, int]:
        """Shared streaming encryption core (file and stream inputs).

        Args:
            chunks: Plaintext blocks of any size.
            destination: ``.enc`` output path.
            master_key: Vault master key.
            vault_id: Owning vault identifier.
            recording_id: Recording identifier.

        Returns:
            tuple[int, int]: ``(chunk_count, plaintext_size)``.
        """
        data_key = secrets.token_bytes(32)
        wrap_nonce = secrets.token_bytes(12)
        wrapped_key = KeyManager.wrap_data_key(
            data_key, master_key, wrap_nonce
        )
        header_bytes = write_header(
            vault_id=vault_id,
            recording_id=recording_id,
            chunk_size=self._chunk_size,
            wrap_nonce=wrap_nonce,
            wrapped_key=wrapped_key,
        )
        tmp_path = self._temp_sibling(destination)
        chunk_count = 0
        plaintext_size = 0
        try:
            with tmp_path.open("wb") as dst:
                dst.write(header_bytes)
                buffer = bytearray()
                sequence = 0

                def _emit(block: bytes) -> None:
                    nonlocal sequence, plaintext_size
                    nonce = secrets.token_bytes(CHUNK_NONCE_LEN)
                    aad = build_aad(vault_id, recording_id, sequence, False)
                    ciphertext = AESGCM(data_key).encrypt(nonce, block, aad)
                    dst.write(encode_chunk(nonce, ciphertext, False))
                    sequence += 1
                    plaintext_size += len(block)

                for piece in chunks:
                    if not piece:
                        continue
                    buffer.extend(piece)
                    while len(buffer) >= self._chunk_size:
                        _emit(bytes(buffer[: self._chunk_size]))
                        del buffer[: self._chunk_size]
                if buffer:
                    _emit(bytes(buffer))
                    buffer.clear()
                chunk_count = sequence
                # Authenticated completion marker binds total count.
                final_nonce = secrets.token_bytes(CHUNK_NONCE_LEN)
                final_aad = build_aad(
                    vault_id, recording_id, sequence, True, chunk_count
                )
                final_ct = AESGCM(data_key).encrypt(
                    final_nonce, FINAL_MARKER_PLAINTEXT, final_aad
                )
                dst.write(encode_chunk(final_nonce, final_ct, True))
            tmp_path.replace(destination)
        except BaseException:
            self._remove_quietly(tmp_path)
            raise
        finally:
            _wipe_bytearray(data_key)  # ephemeral local; see helper note
        return chunk_count, plaintext_size

    # -- Decryption -----------------------------------------------------------

    def decrypt_iter(
        self,
        source: Path,
        master_key: bytes,
        expected_vault_id: str | None = None,
    ) -> Iterator[bytes]:
        """Yield authenticated plaintext blocks (progressive playback).

        Each block is produced only after its chunk tag verifies —
        unauthenticated bytes never reach the consumer.  The
        completion marker is verified at the end; if it is missing
        or invalid, :class:`IntegrityError` is raised *after* the
        last data block, and callers must treat the whole recording
        as invalid (playback reports failure rather than success).

        Args:
            source: ``.enc`` file to decrypt.
            master_key: Unlocked vault master key.
            expected_vault_id: Required header vault id, or ``None``.

        Yields:
            bytes: Verified plaintext blocks in chunk order.

        Raises:
            IntegrityError: On any authentication/format failure.
            FileNotFoundError: If the source does not exist.
        """
        source = Path(source)
        if not source.exists():
            raise FileNotFoundError(
                f"Encrypted recording not found: {source}"
            )
        with source.open("rb") as src:
            prefix = src.read(65536)
            try:
                header, offset = parse_header(prefix)
            except ValueError as err:
                raise IntegrityError(
                    f"Invalid encrypted file: {err}"
                ) from err
            if (
                expected_vault_id is not None
                and header.vault_id != expected_vault_id
            ):
                raise IntegrityError(
                    "Recording belongs to a different vault; refusing"
                )
            data_key = KeyManager.unwrap_data_key(
                header.wrapped_key, master_key, header.wrap_nonce
            )
            src.seek(offset)
            sequence = 0
            verified_final = False
            while True:
                head = src.read(17)
                if len(head) == 0:
                    break
                if len(head) < 17:
                    raise IntegrityError(
                        f"Truncated chunk header at sequence {sequence}"
                    )
                nonce = head[:12]
                ciphertext_len = int.from_bytes(head[12:16], "big")
                is_final = bool(head[16] & 0x01)
                ciphertext = src.read(ciphertext_len)
                if len(ciphertext) != ciphertext_len:
                    raise IntegrityError(
                        f"Truncated chunk at sequence {sequence}"
                    )
                if is_final:
                    aad = build_aad(
                        header.vault_id, header.recording_id,
                        sequence, True, sequence,
                    )
                    plaintext = self._decrypt_chunk(
                        data_key, nonce, ciphertext, aad, sequence
                    )
                    if plaintext != FINAL_MARKER_PLAINTEXT:
                        raise IntegrityError(
                            "Invalid completion marker payload"
                        )
                    verified_final = True
                    if src.read(1):
                        raise IntegrityError(
                            "Trailing data after completion marker"
                        )
                    break
                aad = build_aad(
                    header.vault_id, header.recording_id, sequence, False
                )
                yield self._decrypt_chunk(
                    data_key, nonce, ciphertext, aad, sequence
                )
                sequence += 1
            if not verified_final:
                raise IntegrityError(
                    "Missing completion marker; recording is incomplete"
                )

    def decrypt_file(
        self,
        source: Path,
        destination: Path,
        master_key: bytes,
        expected_vault_id: str | None = None,
    ) -> tuple[FileHeader, int]:
        """Decrypt and fully verify ``source`` into ``destination``.

        Every chunk and the final marker are authenticated before the
        temporary plaintext is atomically moved to ``destination``.
        On *any* failure the temporary file is deleted and no output
        is produced.

        Args:
            source: ``.enc`` file to decrypt.
            destination: Plaintext output path.
            master_key: Unlocked vault master key.
            expected_vault_id: When given, the file header's vault id
                must match (cross-vault mixing is rejected).

        Returns:
            tuple[FileHeader, int]: Parsed header and chunk count.

        Raises:
            IntegrityError: On truncation, reordering, tampering,
                missing final marker, or vault mismatch.
            FileNotFoundError: If the source does not exist.
        """
        source = Path(source)
        destination = Path(destination)
        if not source.exists():
            raise FileNotFoundError(f"Encrypted recording not found: {source}")

        tmp_path = self._temp_sibling(destination)
        try:
            header, chunk_count = self._decrypt_to_temp(
                source, tmp_path, master_key, expected_vault_id
            )
            tmp_path.replace(destination)
            return header, chunk_count
        except BaseException:
            self._remove_quietly(tmp_path)
            raise

    def _decrypt_to_temp(
        self,
        source: Path,
        tmp_path: Path,
        master_key: bytes,
        expected_vault_id: str | None,
    ) -> tuple[FileHeader, int]:
        """Stream-decrypt into ``tmp_path`` verifying every chunk.

        Args:
            source: Encrypted input.
            tmp_path: Temporary plaintext output.
            master_key: Vault master key.
            expected_vault_id: Required vault id, or ``None``.

        Returns:
            tuple[FileHeader, int]: Header and data-chunk count.

        Raises:
            IntegrityError: On any authentication/format failure.
        """
        # Read just enough for the header first.
        with source.open("rb") as src:
            prefix = src.read(65536)
            try:
                header, offset = parse_header(prefix)
            except ValueError as err:
                raise IntegrityError(f"Invalid encrypted file: {err}") from err
            if (
                expected_vault_id is not None
                and header.vault_id != expected_vault_id
            ):
                raise IntegrityError(
                    "Recording belongs to a different vault "
                    f"(header {header.vault_id[:8]}…, expected "
                    f"{expected_vault_id[:8]}…); refusing to mix vaults"
                )
            data_key = KeyManager.unwrap_data_key(
                header.wrapped_key, master_key, header.wrap_nonce
            )
            # Position the stream right after the header.
            src.seek(offset)
            sequence = 0
            verified_final = False
            with tmp_path.open("wb") as dst:
                while True:
                    chunk_start = src.tell()
                    head = src.read(17)
                    if len(head) == 0:
                        break
                    if len(head) < 17:
                        raise IntegrityError(
                            f"Truncated chunk header at sequence {sequence}"
                        )
                    nonce = head[:12]
                    ciphertext_len = int.from_bytes(head[12:16], "big")
                    is_final = bool(head[16] & 0x01)
                    ciphertext = src.read(ciphertext_len)
                    if len(ciphertext) != ciphertext_len:
                        raise IntegrityError(
                            f"Truncated chunk at sequence {sequence}"
                        )
                    if is_final:
                        aad = build_aad(
                            header.vault_id, header.recording_id,
                            sequence, True, sequence,
                        )
                        plaintext = self._decrypt_chunk(
                            data_key, nonce, ciphertext, aad, sequence
                        )
                        if plaintext != FINAL_MARKER_PLAINTEXT:
                            raise IntegrityError(
                                "Invalid completion marker payload"
                            )
                        verified_final = True
                        # Nothing may follow the final marker.
                        if src.read(1):
                            raise IntegrityError(
                                "Trailing data after completion marker"
                            )
                        break
                    aad = build_aad(
                        header.vault_id, header.recording_id, sequence, False
                    )
                    plaintext = self._decrypt_chunk(
                        data_key, nonce, ciphertext, aad, sequence
                    )
                    if len(plaintext) > header.chunk_size:
                        raise IntegrityError(
                            f"Chunk {sequence} exceeds declared chunk size"
                        )
                    dst.write(plaintext)
                    sequence += 1
            if not verified_final:
                raise IntegrityError(
                    "Missing completion marker; recording is incomplete "
                    "or truncated"
                )
            return header, sequence

    @staticmethod
    def _decrypt_chunk(
        data_key: bytes,
        nonce: bytes,
        ciphertext: bytes,
        aad: bytes,
        sequence: int,
    ) -> bytes:
        """Decrypt one chunk, converting tag failure to IntegrityError.

        Args:
            data_key: Per-recording key.
            nonce: Chunk nonce.
            ciphertext: Ciphertext+tag.
            aad: Authenticated data for this sequence.
            sequence: Chunk index (for error messages).

        Returns:
            bytes: Verified plaintext.

        Raises:
            IntegrityError: If authentication fails.
        """
        try:
            return AESGCM(data_key).decrypt(nonce, ciphertext, aad)
        except InvalidTag as err:
            raise IntegrityError(
                f"Chunk {sequence} failed authentication "
                "(tampered, reordered, or wrong recording)"
            ) from err

    # -- Utilities ----------------------------------------------------------------

    @staticmethod
    def _temp_sibling(destination: Path) -> Path:
        """Create a secure temp path next to ``destination``.

        Args:
            destination: Final output path.

        Returns:
            Path: A fresh, unpredictable temporary sibling path.
        """
        fd, name = tempfile.mkstemp(
            prefix=".tmp-", suffix=".part", dir=str(destination.parent)
        )
        import os

        os.close(fd)
        return Path(name)

    @staticmethod
    def _remove_quietly(path: Path) -> None:
        """Delete ``path`` if present, suppressing OS errors."""
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _wipe_bytearray(data: bytes) -> None:
    """Best-effort in-place zeroing when ``data`` is mutable.

    ``bytes`` is immutable, so this is a documented no-op guard for
    API symmetry with :func:`security.key_manager.wipe`.  The data
    key exists only as a short-lived local; CPython will reclaim it.

    Args:
        data: Key bytes (immutable — cannot be zeroed in place).
    """
    _ = data
