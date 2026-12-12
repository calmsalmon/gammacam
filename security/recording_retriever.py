"""Secure retrieval: verified decryption to an owner-chosen path.

Decryption always goes through :class:`EncryptionManager`, which
authenticates every chunk (and the completion marker) into a
temporary file before atomically moving it to the destination.  A
recording that fails verification produces **no** output file.
Exports are ordinary plaintext video — the UI/docs must say so.

Path safety: destinations must be absolute or relative-to-cwd paths
that stay inside the caller's chosen export directory when one is
given; ``..`` traversal outside it is rejected, existing files are
never overwritten without explicit confirmation.
"""

from __future__ import annotations

import logging
from pathlib import Path

from security.encryption_manager import EncryptionManager
from security.exceptions import VaultError
from security.models import RecordingMetadata
from security.vault_manager import VaultManager

__all__ = ["RecordingRetriever"]

logger = logging.getLogger(__name__)


class RecordingRetriever:
    """Decrypts vault recordings on behalf of an unlocked vault.

    Args:
        vault: Unlocked (or unlockable) vault manager.
    """

    def __init__(self, vault: VaultManager) -> None:
        self._vault = vault
        self._encryption: EncryptionManager = vault.encryption_manager

    # -- Listing ------------------------------------------------------------

    def list_recordings(self) -> list[RecordingMetadata]:
        """Return metadata for all recordings in the vault."""
        return self._vault.list_recordings()

    def find(self, recording_id: str) -> RecordingMetadata:
        """Find metadata by full or short recording id.

        Args:
            recording_id: Full UUID hex or its 12-char prefix.

        Returns:
            RecordingMetadata: Matching metadata.

        Raises:
            VaultError: If no recording matches.
        """
        for record in self.list_recordings():
            if record.recording_id.startswith(recording_id):
                return record
        raise VaultError(
            f"No recording matching {recording_id!r} in this vault"
        )

    # -- Decryption -----------------------------------------------------------

    def decrypt_recording(
        self,
        recording_id: str,
        destination: Path,
        overwrite: bool = False,
        export_root: Path | None = None,
    ) -> Path:
        """Decrypt one recording to ``destination`` after verification.

        Args:
            recording_id: Full or short recording id.
            destination: Plaintext output path (e.g. ``clip.mp4``).
            overwrite: Allow replacing an existing destination file.
            export_root: When given, the resolved destination must
                stay inside this directory.

        Returns:
            Path: The written plaintext file.

        Raises:
            VaultError: On locked vault, path violations, existing
                file refusal, or integrity failure (no output left).
        """
        destination = Path(destination)
        self._validate_destination(destination, overwrite, export_root)
        metadata = self.find(recording_id)
        source = self._vault.recording_path(metadata.recording_id)
        master_key = self._vault.require_master_key()
        destination.parent.mkdir(parents=True, exist_ok=True)
        self._encryption.decrypt_file(
            source,
            destination,
            master_key,
            expected_vault_id=metadata.vault_id,
        )
        logger.info(
            "Exported recording %s -> %s (%d bytes plaintext)",
            metadata.recording_id[:12], destination,
            destination.stat().st_size,
        )
        return destination

    @staticmethod
    def _validate_destination(
        destination: Path, overwrite: bool, export_root: Path | None
    ) -> None:
        """Reject traversal, missing parents, and unconfirmed overwrites.

        Args:
            destination: Requested output path.
            overwrite: Whether replacing is allowed.
            export_root: Optional confinement directory.

        Raises:
            VaultError: If the destination is unsafe or exists.
        """
        resolved = destination.resolve()
        if export_root is not None:
            root = Path(export_root).resolve()
            try:
                resolved.relative_to(root)
            except ValueError as err:
                raise VaultError(
                    f"Destination {resolved} escapes export root {root}"
                ) from err
        if resolved.exists() and not overwrite:
            raise VaultError(
                f"Destination already exists: {resolved} "
                "(pass overwrite=True to replace it)"
            )
        if destination.suffix.lower() == ".enc":
            raise VaultError(
                "Decrypted exports must not use the .enc extension"
            )
