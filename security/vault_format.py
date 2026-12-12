"""Binary format for encrypted recording files (``.enc``).

Layout (all integers big-endian)::

    Header (fixed 48 bytes):
        magic            8s   b"NDVLT001"
        format_version   I    1
        chunk_size       I    plaintext bytes per chunk (1 MiB)
        vault_id_len     H
        recording_id_len H
        reserved         28s  zero padding
    Variable header:
        vault_id         vault_id_len bytes (ASCII hex)
        recording_id     recording_id_len bytes (ASCII hex)
    Wrapped data key block:
        wrap_nonce       12 bytes
        wrapped_len      I    (32-byte key + 16-byte tag = 48)
        wrapped_key      wrapped_len bytes (AES-GCM under master key)
    Then a sequence of chunk records, each:
        nonce            12 bytes
        ciphertext_len   I    (plaintext_len + 16-byte tag)
        flags            B    bit0 = final marker
        ciphertext       ciphertext_len bytes
    The stream ends with exactly one final-marker chunk whose
    plaintext is b"END" and whose AAD binds the total chunk count.

Authenticated data (AAD) for chunk *i*:
    b"NDV1" | vault_id | b"|" | recording_id | b"|" | str(i) |
    b"|" | str(chunk_count_or_unknown) | b"|" | final-flag

Because the sequence number, recording identity, and vault identity
are inside the AAD, reordered/inserted/deleted chunks and files mixed
between vaults all fail tag verification.  A missing final marker
(truncation) is likewise rejected: decryption only succeeds once the
marker has been authenticated.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

__all__ = [
    "CHUNK_NONCE_LEN",
    "DEFAULT_CHUNK_SIZE",
    "FINAL_MARKER_PLAINTEXT",
    "FORMAT_MAGIC",
    "FORMAT_VERSION",
    "HEADER_STRUCT",
    "WRAP_NONCE_LEN",
    "ChunkRecord",
    "FileHeader",
    "build_aad",
    "parse_header",
    "write_header",
]

FORMAT_MAGIC = b"NDVLT001"
FORMAT_VERSION = 1
DEFAULT_CHUNK_SIZE = 1024 * 1024  # 1 MiB
CHUNK_NONCE_LEN = 12  # AES-GCM standard nonce
WRAP_NONCE_LEN = 12
FINAL_MARKER_PLAINTEXT = b"END"
_FLAG_FINAL = 0x01

HEADER_STRUCT = struct.Struct(">8sIIHH28s")
# Header is followed by vault_id + recording_id bytes, then the
# wrapped-key block: nonce(12) + len(I) + wrapped bytes.
_WRAP_HEADER = struct.Struct(">12sI")
_CHUNK_HEADER = struct.Struct(">12sIB")


@dataclass(frozen=True, slots=True)
class FileHeader:
    """Parsed ``.enc`` file header.

    Attributes:
        chunk_size: Plaintext bytes per chunk.
        vault_id: Owning vault identifier (hex string).
        recording_id: Recording identifier (hex string).
        wrap_nonce: Nonce used to wrap the recording data key.
        wrapped_key: Wrapped data key (key + tag bytes).
    """

    chunk_size: int
    vault_id: str
    recording_id: str
    wrap_nonce: bytes
    wrapped_key: bytes


@dataclass(frozen=True, slots=True)
class ChunkRecord:
    """One encrypted chunk read from a ``.enc`` stream.

    Attributes:
        nonce: AES-GCM nonce.
        ciphertext: Ciphertext including the 16-byte tag.
        is_final: Whether this is the completion marker chunk.
    """

    nonce: bytes
    ciphertext: bytes
    is_final: bool


def write_header(
    vault_id: str,
    recording_id: str,
    chunk_size: int,
    wrap_nonce: bytes,
    wrapped_key: bytes,
) -> bytes:
    """Serialize the fixed+variance header and wrapped-key block.

    Args:
        vault_id: Vault identifier hex string.
        recording_id: Recording identifier hex string.
        chunk_size: Plaintext chunk size in bytes.
        wrap_nonce: Nonce for the key wrap.
        wrapped_key: Wrapped data key bytes.

    Returns:
        bytes: Header bytes ready to write at offset 0.
    """
    vault_bytes = vault_id.encode("ascii")
    recording_bytes = recording_id.encode("ascii")
    header = HEADER_STRUCT.pack(
        FORMAT_MAGIC, FORMAT_VERSION, chunk_size,
        len(vault_bytes), len(recording_bytes), b"\x00" * 28,
    )
    wrap_block = _WRAP_HEADER.pack(wrap_nonce, len(wrapped_key)) + wrapped_key
    return header + vault_bytes + recording_bytes + wrap_block


def parse_header(data: bytes) -> tuple[FileHeader, int]:
    """Parse header bytes from the start of a ``.enc`` stream.

    Args:
        data: Leading bytes of the file (at least the header size).

    Returns:
        tuple[FileHeader, int]: Parsed header and bytes consumed.

    Raises:
        ValueError: If the magic/version/lengths are invalid.
    """
    if len(data) < HEADER_STRUCT.size:
        raise ValueError("Encrypted file too short for header")
    magic, version, chunk_size, vault_len, recording_len, _res = (
        HEADER_STRUCT.unpack_from(data, 0)
    )
    if magic != FORMAT_MAGIC:
        raise ValueError(f"Bad magic {magic!r}; not a vault recording")
    if version != FORMAT_VERSION:
        raise ValueError(f"Unsupported recording format version {version}")
    offset = HEADER_STRUCT.size
    end_id = offset + vault_len + recording_len
    if len(data) < end_id + _WRAP_HEADER.size:
        raise ValueError("Encrypted file truncated in header")
    vault_id = data[offset:offset + vault_len].decode("ascii")
    recording_id = data[offset + vault_len:end_id].decode("ascii")
    wrap_nonce, wrapped_len = _WRAP_HEADER.unpack_from(data, end_id)
    offset = end_id + _WRAP_HEADER.size
    wrapped_key = data[offset:offset + wrapped_len]
    if len(wrapped_key) != wrapped_len:
        raise ValueError("Encrypted file truncated in wrapped key block")
    header = FileHeader(
        chunk_size=chunk_size,
        vault_id=vault_id,
        recording_id=recording_id,
        wrap_nonce=wrap_nonce,
        wrapped_key=wrapped_key,
    )
    return header, offset + wrapped_len


def build_aad(
    vault_id: str,
    recording_id: str,
    sequence: int,
    is_final: bool,
    total_chunks: int = -1,
) -> bytes:
    """Build authenticated associated data for one chunk.

    Args:
        vault_id: Owning vault identifier.
        recording_id: Recording identifier.
        sequence: Zero-based chunk sequence number.
        is_final: Whether this chunk is the completion marker.
        total_chunks: Total data-chunk count; only bound for the
            final marker (``-1`` for data chunks, whose count is
            authenticated indirectly by the marker).

    Returns:
        bytes: AAD to pass to AES-GCM encrypt/decrypt.
    """
    return (
        b"NDV1|" + vault_id.encode("ascii")
        + b"|" + recording_id.encode("ascii")
        + b"|" + str(sequence).encode("ascii")
        + b"|" + str(total_chunks if is_final else -1).encode("ascii")
        + b"|" + (b"1" if is_final else b"0")
    )


def encode_chunk(nonce: bytes, ciphertext: bytes, is_final: bool) -> bytes:
    """Serialize one chunk record.

    Args:
        nonce: 12-byte AES-GCM nonce.
        ciphertext: Ciphertext incl. tag.
        is_final: Final-marker flag.

    Returns:
        bytes: Chunk record bytes.
    """
    flags = _FLAG_FINAL if is_final else 0
    return (
        _CHUNK_HEADER.pack(nonce, len(ciphertext), flags) + ciphertext
    )


def decode_chunk_header(data: bytes) -> tuple[ChunkRecord, int] | None:
    """Parse one chunk record from a bytes prefix.

    Args:
        data: Remaining stream bytes starting at a chunk boundary.

    Returns:
        tuple[ChunkRecord, int] | None: The chunk and bytes consumed,
            or ``None`` when fewer than a full chunk is present.
    """
    if len(data) < _CHUNK_HEADER.size:
        return None
    nonce, ciphertext_len, flags = _CHUNK_HEADER.unpack_from(data, 0)
    end = _CHUNK_HEADER.size + ciphertext_len
    if len(data) < end:
        return None
    chunk = ChunkRecord(
        nonce=nonce,
        ciphertext=data[_CHUNK_HEADER.size:end],
        is_final=bool(flags & _FLAG_FINAL),
    )
    return chunk, end
