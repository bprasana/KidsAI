"""Unit tests for :mod:`services.context_loader` (DA-5)."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from services.context_loader import (
    PRIORITY_PAGES,
    WIKI_PAGES,
    build_wiki_context,
    load_wiki_to_store,
    seed_wiki_if_missing,
    write_wiki_from_store,
)
from services.ephemeral_store import EphemeralStore


def _key() -> bytes:
    return os.urandom(32)


def _seed_templates(tmp_path: Path) -> Path:
    templates = tmp_path / "templates"
    templates.mkdir()
    for page in WIKI_PAGES:
        (templates / page).write_text(f"# {page}\n\nseed content for {page}\n", encoding="utf-8")
    return templates


def test_seed_wiki_if_missing_creates_encrypted_files(tmp_path: Path) -> None:
    child_id = uuid.uuid4()
    data_dir = tmp_path / "data"
    templates = _seed_templates(tmp_path)
    seed_wiki_if_missing(child_id, _key(), data_dir, templates)
    wiki_dir = data_dir / str(child_id) / "wiki"
    for page in WIKI_PAGES:
        enc = wiki_dir / f"{page}.enc"
        assert enc.exists(), f"{page} not seeded"
        assert enc.read_bytes() != (templates / page).read_bytes()


def test_seed_wiki_if_missing_idempotent(tmp_path: Path) -> None:
    child_id = uuid.uuid4()
    data_dir = tmp_path / "data"
    templates = _seed_templates(tmp_path)
    key = _key()
    seed_wiki_if_missing(child_id, key, data_dir, templates)
    wiki_dir = data_dir / str(child_id) / "wiki"
    first_blob = (wiki_dir / "index.md.enc").read_bytes()
    seed_wiki_if_missing(child_id, key, data_dir, templates)
    assert (wiki_dir / "index.md.enc").read_bytes() == first_blob


def test_load_wiki_to_store_decrypts_back(tmp_path: Path) -> None:
    child_id = uuid.uuid4()
    data_dir = tmp_path / "data"
    templates = _seed_templates(tmp_path)
    key = _key()
    seed_wiki_if_missing(child_id, key, data_dir, templates)
    store = EphemeralStore()
    load_wiki_to_store(child_id, "sess-1", key, data_dir, store)
    for page in WIKI_PAGES:
        value = store.get("sess-1", page)
        assert isinstance(value, str)
        assert page in value or "seed content" in value


def test_write_wiki_from_store_roundtrip(tmp_path: Path) -> None:
    child_id = uuid.uuid4()
    data_dir = tmp_path / "data"
    templates = _seed_templates(tmp_path)
    key = _key()
    seed_wiki_if_missing(child_id, key, data_dir, templates)
    store = EphemeralStore()
    load_wiki_to_store(child_id, "sess-1", key, data_dir, store)
    store.put("sess-1", "profile.md", "# Profile\n- **Nickname**: zippy\n")
    write_wiki_from_store(
        child_id, "sess-1", key, data_dir, store, only_changed={"profile.md"}
    )
    store2 = EphemeralStore()
    load_wiki_to_store(child_id, "sess-2", key, data_dir, store2)
    profile = store2.get("sess-2", "profile.md")
    assert isinstance(profile, str)
    assert "zippy" in profile


def test_write_wiki_from_store_skips_unchanged(tmp_path: Path) -> None:
    child_id = uuid.uuid4()
    data_dir = tmp_path / "data"
    templates = _seed_templates(tmp_path)
    key = _key()
    seed_wiki_if_missing(child_id, key, data_dir, templates)
    store = EphemeralStore()
    load_wiki_to_store(child_id, "sess-1", key, data_dir, store)
    wiki_dir = data_dir / str(child_id) / "wiki"
    interests_blob_before = (wiki_dir / "interests.md.enc").read_bytes()
    store.put("sess-1", "interests.md", "# interests\n- changed!\n")
    write_wiki_from_store(
        child_id, "sess-1", key, data_dir, store, only_changed={"profile.md"}
    )
    assert (wiki_dir / "interests.md.enc").read_bytes() == interests_blob_before


def test_build_wiki_context_priority_order_and_truncate(tmp_path: Path) -> None:
    child_id = uuid.uuid4()
    data_dir = tmp_path / "data"
    templates = _seed_templates(tmp_path)
    key = _key()
    seed_wiki_if_missing(child_id, key, data_dir, templates)
    store = EphemeralStore()
    load_wiki_to_store(child_id, "sess-1", key, data_dir, store)
    ctx = build_wiki_context("sess-1", store, max_chars=2000)
    assert "## profile.md" in ctx
    profile_idx = ctx.index("## profile.md")
    index_idx = ctx.index("## index.md") if "## index.md" in ctx else len(ctx)
    assert profile_idx < index_idx
    assert PRIORITY_PAGES[0] == "profile.md"


def test_build_wiki_context_respects_max_chars(tmp_path: Path) -> None:
    store = EphemeralStore()
    big = "x" * 5000
    for page in WIKI_PAGES:
        store.put("sess-2", page, f"# {page}\n{big}")
    ctx = build_wiki_context("sess-2", store, max_chars=1500)
    assert len(ctx) <= 1500


def test_session_log_trim_keeps_recent_entries(tmp_path: Path) -> None:
    """Newest-on-top convention: keep the first 5 of 10 entries (the most recent)."""
    store = EphemeralStore()
    log_md = "# Session Log\n\nFormat note line.\n\n"
    for i in range(10):
        log_md += f"- 2026-05-0{i % 9 + 1} 12:00 — 30 — entry {i}\n"
    store.put("sess-1", "session-log.md", log_md)
    ctx = build_wiki_context("sess-1", store, max_chars=10000)
    # newest are first → entries 0..4 kept, entries 5..9 dropped
    for kept in range(5):
        assert f"entry {kept}" in ctx
    for dropped in range(5, 10):
        assert f"entry {dropped}" not in ctx
