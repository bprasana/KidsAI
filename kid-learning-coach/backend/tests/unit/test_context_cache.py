"""Unit tests for ``services.context_cache`` (DA-6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from services import context_cache as cache_mod
from services.context_cache import ContextCache


@pytest.fixture
def cache() -> ContextCache:
    return ContextCache()


def test_get_or_create_returns_same_cache_id_for_same_session_and_prompt(
    cache: ContextCache,
) -> None:
    session = "session-aaa"
    prompt = "You are a friendly buddy. Be Socratic."
    first = cache.get_or_create(session, prompt, ttl_seconds=600)
    second = cache.get_or_create(session, prompt, ttl_seconds=600)
    assert first.cache_id == second.cache_id
    assert cache.hits() == 1
    assert cache.misses() == 1


def test_different_session_creates_different_cache_id(cache: ContextCache) -> None:
    prompt = "You are a friendly buddy."
    a = cache.get_or_create("session-a", prompt, ttl_seconds=600)
    b = cache.get_or_create("session-b", prompt, ttl_seconds=600)
    assert a.cache_id != b.cache_id
    assert cache.misses() == 2
    assert cache.hits() == 0


def test_changing_prompt_creates_new_cache_id(cache: ContextCache) -> None:
    session = "session-x"
    a = cache.get_or_create(session, "prompt-v1", ttl_seconds=600)
    b = cache.get_or_create(session, "prompt-v2", ttl_seconds=600)
    assert a.cache_id != b.cache_id
    assert cache.misses() == 2


def test_invalidate_drops_entry(cache: ContextCache) -> None:
    session = "session-rm"
    prompt = "p"
    a = cache.get_or_create(session, prompt, ttl_seconds=600)
    cache.invalidate(session)
    b = cache.get_or_create(session, prompt, ttl_seconds=600)
    assert a.cache_id != b.cache_id
    assert cache.misses() == 2


def test_invalidate_unknown_session_is_no_op(cache: ContextCache) -> None:
    cache.invalidate("never-existed")


def test_ttl_expiry_creates_a_new_cache_id(
    cache: ContextCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_now = datetime.now(UTC)
    monkeypatch.setattr(cache_mod, "_now", lambda: real_now)
    first = cache.get_or_create("s", "prompt", ttl_seconds=10)
    monkeypatch.setattr(cache_mod, "_now", lambda: real_now + timedelta(seconds=999))
    second = cache.get_or_create("s", "prompt", ttl_seconds=10)
    assert first.cache_id != second.cache_id
    assert cache.misses() == 2


def test_hits_and_misses_counters_update(cache: ContextCache) -> None:
    cache.get_or_create("s", "p", ttl_seconds=60)
    cache.get_or_create("s", "p", ttl_seconds=60)
    cache.get_or_create("s", "p", ttl_seconds=60)
    assert cache.misses() == 1
    assert cache.hits() == 2


def test_reset_clears_state(cache: ContextCache) -> None:
    cache.get_or_create("s", "p", ttl_seconds=60)
    cache.get_or_create("s", "p", ttl_seconds=60)
    assert cache.hits() == 1
    cache.reset()
    assert cache.hits() == 0
    assert cache.misses() == 0
    cache.get_or_create("s", "p", ttl_seconds=60)
    assert cache.misses() == 1


def test_singleton_is_stable() -> None:
    a = cache_mod.get_context_cache()
    b = cache_mod.get_context_cache()
    assert a is b
    cache_mod._reset_context_cache_for_tests()
    c = cache_mod.get_context_cache()
    assert c is not a
