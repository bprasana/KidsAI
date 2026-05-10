"""Wiki-page seeding, decryption, and prompt-context assembly.

Wiki layout on disk::

    data/{child_id}/wiki/
        index.md.enc
        profile.md.enc
        interests.md.enc
        learning-state.md.enc
        strengths.md.enc
        session-log.md.enc

Each ``.enc`` file is ``nonce(12) || ciphertext_with_tag`` per
:mod:`services.encryption_service`. The orchestrator decrypts them all into
:class:`EphemeralStore` at session start and re-encrypts changed pages at
session end.

Logging policy: never log page content, only metadata + hash IDs.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from services.encryption_service import (
    decrypt_file_from_path,
    encrypt_file_to_path,
)
from services.ephemeral_store import EphemeralStore
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

WIKI_PAGES: tuple[str, ...] = (
    "index.md",
    "profile.md",
    "interests.md",
    "learning-state.md",
    "strengths.md",
    "session-log.md",
)

PRIORITY_PAGES: tuple[str, ...] = (
    "profile.md",
    "interests.md",
    "learning-state.md",
    "strengths.md",
    "session-log.md",
    "index.md",
)


def _wiki_dir(child_id: uuid.UUID, data_dir: Path) -> Path:
    return data_dir / str(child_id) / "wiki"


def seed_wiki_if_missing(
    child_id: uuid.UUID,
    child_key: bytes,
    data_dir: Path,
    templates_dir: Path,
) -> None:
    """Copy template wiki pages into encrypted on-disk wiki if not seeded."""
    wiki_dir = _wiki_dir(child_id, data_dir)
    sentinel = wiki_dir / "index.md.enc"
    if sentinel.exists():
        return
    wiki_dir.mkdir(parents=True, exist_ok=True)
    seeded = 0
    for page in WIKI_PAGES:
        template = templates_dir / page
        if not template.exists():
            log.warning("wiki_template_missing", extra={"page": page})
            continue
        encrypt_file_to_path(template.read_bytes(), child_key, wiki_dir / f"{page}.enc")
        seeded += 1
    log.info(
        "wiki_seeded",
        extra={"child_id_hash": hash_id(str(child_id)), "page_count": seeded},
    )


def load_wiki_to_store(
    child_id: uuid.UUID,
    child_session_id: str,
    child_key: bytes,
    data_dir: Path,
    store: EphemeralStore,
) -> None:
    """Decrypt every existing wiki page on disk into the ephemeral store."""
    wiki_dir = _wiki_dir(child_id, data_dir)
    loaded = 0
    for page in WIKI_PAGES:
        path = wiki_dir / f"{page}.enc"
        if not path.exists():
            continue
        plaintext = decrypt_file_from_path(path, child_key).decode("utf-8")
        store.put(child_session_id, page, plaintext)
        loaded += 1
    log.info(
        "wiki_loaded",
        extra={
            "child_id_hash": hash_id(str(child_id)),
            "child_session_id_hash": hash_id(child_session_id),
            "page_count": loaded,
        },
    )


def write_wiki_from_store(
    child_id: uuid.UUID,
    child_session_id: str,
    child_key: bytes,
    data_dir: Path,
    store: EphemeralStore,
    only_changed: set[str] | None = None,
) -> None:
    """Encrypt the in-memory wiki pages back to disk (atomic per page)."""
    wiki_dir = _wiki_dir(child_id, data_dir)
    wiki_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    for page in WIKI_PAGES:
        if only_changed is not None and page not in only_changed:
            continue
        value = store.get(child_session_id, page)
        if value is None:
            continue
        if isinstance(value, bytes):
            blob = value
        else:
            blob = value.encode("utf-8")
        encrypt_file_to_path(blob, child_key, wiki_dir / f"{page}.enc")
        written += 1
    log.info(
        "wiki_persisted",
        extra={
            "child_id_hash": hash_id(str(child_id)),
            "child_session_id_hash": hash_id(child_session_id),
            "changed_only": only_changed is not None,
            "page_count": written,
        },
    )


def build_wiki_context(
    child_session_id: str,
    store: EphemeralStore,
    max_chars: int = 6000,
) -> str:
    """Concatenate priority wiki pages, truncated to ``max_chars``.

    Pages appear in the order ``PRIORITY_PAGES``. The session log is trimmed
    to the most recent 5 entries so the prompt stays bounded.
    """
    parts: list[str] = []
    used = 0
    for page in PRIORITY_PAGES:
        value = store.get(child_session_id, page)
        if value is None:
            continue
        text = value if isinstance(value, str) else value.decode("utf-8")
        if page == "session-log.md":
            text = _trim_session_log(text)
        chunk = f"## {page}\n{text.strip()}\n"
        if used + len(chunk) >= max_chars:
            remaining = max_chars - used
            if remaining > 0:
                parts.append(chunk[:remaining])
            break
        parts.append(chunk)
        used += len(chunk)
    return "\n".join(parts)


def _trim_session_log(content: str, keep: int = 5) -> str:
    """Keep the page header + the most recent ``keep`` log entries."""
    lines = content.splitlines()
    head: list[str] = []
    entries: list[str] = []
    for line in lines:
        if line.startswith("- ") and entries is not None:
            entries.append(line)
        elif not entries:
            head.append(line)
    trimmed = entries[:keep]
    return "\n".join(head + trimmed).strip()
