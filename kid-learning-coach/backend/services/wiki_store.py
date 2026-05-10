"""Filesystem-backed encrypted CRUD for wiki pages and raw transcripts (DA-7).

Layout on disk (all bytes are AES-256-GCM under the child key)::

    data/{child_id}/
        wiki/
            index.md.enc
            profile.md.enc
            interests.md.enc
            learning-state.md.enc
            strengths.md.enc
            session-log.md.enc
        raw/
            transcripts/
                {session_id}.enc           # immutable Layer 1 transcript
                .compiled_{session_id}     # marker file (empty) for idempotence

This module is the only place inside DA-7 that touches the filesystem; the
:mod:`services.wiki_compiler` pipeline uses it via dependency injection.

Logging policy: never log page content or transcript bytes. Only metadata
(hashed identifiers, page name, byte size).
"""

from __future__ import annotations

import uuid
from pathlib import Path

from services.encryption_service import (
    decrypt_file_from_path,
    encrypt_file_to_path,
)
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

__all__ = ["WikiStore"]


class WikiStore:
    """Encrypted on-disk wiki store + raw-transcript archive."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir

    # ---- path helpers ------------------------------------------------------

    def _wiki_dir(self, child_id: uuid.UUID) -> Path:
        return self._data_dir / str(child_id) / "wiki"

    def _raw_dir(self, child_id: uuid.UUID) -> Path:
        return self._data_dir / str(child_id) / "raw" / "transcripts"

    def page_path(self, child_id: uuid.UUID, page_name: str) -> Path:
        """Return the absolute on-disk path for ``page_name`` (always ``.enc``)."""
        return self._wiki_dir(child_id) / f"{page_name}.enc"

    # ---- page CRUD ---------------------------------------------------------

    def page_exists(self, child_id: uuid.UUID, page_name: str) -> bool:
        return self.page_path(child_id, page_name).exists()

    def list_pages(self, child_id: uuid.UUID) -> list[str]:
        """Return base names like ``profile.md`` (no ``.enc`` suffix)."""
        wiki_dir = self._wiki_dir(child_id)
        if not wiki_dir.exists():
            return []
        out: list[str] = []
        suffix = ".enc"
        for path in wiki_dir.iterdir():
            if path.is_file() and path.name.endswith(suffix):
                out.append(path.name[: -len(suffix)])
        out.sort()
        return out

    def read_page(self, child_id: uuid.UUID, page_name: str, key: bytes) -> str:
        """Decrypt the page on disk and return UTF-8 plaintext."""
        plaintext = decrypt_file_from_path(self.page_path(child_id, page_name), key)
        return plaintext.decode("utf-8")

    def write_page(
        self, child_id: uuid.UUID, page_name: str, content: str, key: bytes
    ) -> None:
        """Encrypt ``content`` and write atomically to ``page_name.enc``."""
        path = self.page_path(child_id, page_name)
        path.parent.mkdir(parents=True, exist_ok=True)
        encrypt_file_to_path(content.encode("utf-8"), key, path)
        log.info(
            "wiki_page_written",
            extra={
                "child_id_hash": hash_id(str(child_id)),
                "page": page_name,
                "size": len(content),
            },
        )

    def delete_page(self, child_id: uuid.UUID, page_name: str) -> None:
        path = self.page_path(child_id, page_name)
        if path.exists():
            path.unlink()

    # ---- raw transcripts + compile marker ----------------------------------

    def write_raw_transcript(
        self, child_id: uuid.UUID, session_id: str, transcript: str, key: bytes
    ) -> None:
        """Persist an encrypted raw transcript for manual review on failure.

        Raw transcripts are immutable Layer 1 data. This method is only
        called by the compile pipeline when both Gemini attempts fail.
        """
        path = self._raw_dir(child_id) / f"{session_id}.enc"
        path.parent.mkdir(parents=True, exist_ok=True)
        encrypt_file_to_path(transcript.encode("utf-8"), key, path)
        log.info(
            "wiki_raw_transcript_stored",
            extra={
                "child_id_hash": hash_id(str(child_id)),
                "session_id_hash": hash_id(session_id),
                "size": len(transcript),
            },
        )

    def transcript_exists(self, child_id: uuid.UUID, session_id: str) -> bool:
        return (self._raw_dir(child_id) / f"{session_id}.enc").exists()

    def mark_compiled(self, child_id: uuid.UUID, session_id: str) -> None:
        """Touch the per-session compile marker so future calls become no-ops."""
        marker = self._raw_dir(child_id) / f".compiled_{session_id}"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        log.info(
            "wiki_compile_marked",
            extra={
                "child_id_hash": hash_id(str(child_id)),
                "session_id_hash": hash_id(session_id),
            },
        )

    def is_compiled(self, child_id: uuid.UUID, session_id: str) -> bool:
        return (self._raw_dir(child_id) / f".compiled_{session_id}").exists()
