"""Unit tests for ``services.wiki_store`` (DA-7)."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag

from services.wiki_store import WikiStore


def _key() -> bytes:
    return os.urandom(32)


@pytest.fixture
def store(tmp_path: Path) -> WikiStore:
    return WikiStore(tmp_path)


@pytest.fixture
def child_id() -> uuid.UUID:
    return uuid.uuid4()


def test_write_then_read_page_roundtrip(
    store: WikiStore, child_id: uuid.UUID
) -> None:
    key = _key()
    store.write_page(child_id, "profile.md", "# Profile\n- **Nickname**: Sparky\n", key)
    assert store.page_exists(child_id, "profile.md")
    text = store.read_page(child_id, "profile.md", key)
    assert "Sparky" in text


def test_read_with_wrong_key_raises_invalid_tag(
    store: WikiStore, child_id: uuid.UUID
) -> None:
    store.write_page(child_id, "profile.md", "secret content", _key())
    with pytest.raises(InvalidTag):
        store.read_page(child_id, "profile.md", _key())


def test_list_pages_returns_md_basenames_not_enc(
    store: WikiStore, child_id: uuid.UUID
) -> None:
    key = _key()
    store.write_page(child_id, "profile.md", "p", key)
    store.write_page(child_id, "interests.md", "i", key)
    store.write_page(child_id, "index.md", "idx", key)
    pages = store.list_pages(child_id)
    assert pages == ["index.md", "interests.md", "profile.md"]
    for page in pages:
        assert not page.endswith(".enc")


def test_list_pages_empty_when_no_wiki_dir(
    store: WikiStore, child_id: uuid.UUID
) -> None:
    assert store.list_pages(child_id) == []


def test_page_path_uses_dot_enc_extension(
    store: WikiStore, child_id: uuid.UUID, tmp_path: Path
) -> None:
    path = store.page_path(child_id, "profile.md")
    assert path.suffix == ".enc"
    assert path.name == "profile.md.enc"
    assert str(path).startswith(str(tmp_path))


def test_delete_page_removes_file(
    store: WikiStore, child_id: uuid.UUID
) -> None:
    key = _key()
    store.write_page(child_id, "profile.md", "x", key)
    assert store.page_exists(child_id, "profile.md")
    store.delete_page(child_id, "profile.md")
    assert not store.page_exists(child_id, "profile.md")
    # Idempotent — delete on non-existent is a no-op.
    store.delete_page(child_id, "profile.md")


def test_write_raw_transcript_writes_encrypted_blob(
    store: WikiStore, child_id: uuid.UUID, tmp_path: Path
) -> None:
    key = _key()
    transcript = "[12:00:00] kid: hi\n[12:00:05] buddy: hello!"
    session_id = "sess-abc-123"
    store.write_raw_transcript(child_id, session_id, transcript, key)
    raw_path = tmp_path / str(child_id) / "raw" / "transcripts" / f"{session_id}.enc"
    assert raw_path.exists()
    blob = raw_path.read_bytes()
    assert transcript.encode("utf-8") not in blob
    assert store.transcript_exists(child_id, session_id)


def test_mark_compiled_creates_marker_file(
    store: WikiStore, child_id: uuid.UUID, tmp_path: Path
) -> None:
    session_id = "sess-1"
    assert not store.is_compiled(child_id, session_id)
    store.mark_compiled(child_id, session_id)
    marker = tmp_path / str(child_id) / "raw" / "transcripts" / f".compiled_{session_id}"
    assert marker.exists()
    assert store.is_compiled(child_id, session_id)


def test_mark_compiled_persists_across_new_store_instance(
    tmp_path: Path, child_id: uuid.UUID
) -> None:
    """File-system based marker survives process restart (= new WikiStore)."""
    store_a = WikiStore(tmp_path)
    session_id = "sess-restart"
    store_a.mark_compiled(child_id, session_id)
    store_b = WikiStore(tmp_path)
    assert store_b.is_compiled(child_id, session_id)


def test_mark_compiled_per_session_independent(
    store: WikiStore, child_id: uuid.UUID
) -> None:
    store.mark_compiled(child_id, "sess-A")
    assert store.is_compiled(child_id, "sess-A")
    assert not store.is_compiled(child_id, "sess-B")
