"""Unit tests for ``services.ephemeral_store``.

Covers TA-1 / DA-4 acceptance criteria:
- put / get / purge basic
- ``purge_session`` zeros the underlying bytearray (defense-in-depth)
- TTL expiry returns ``None`` after the deadline
- ``__del__`` purges without raising
"""

from __future__ import annotations

import time

from services.ephemeral_store import EphemeralStore, get_ephemeral_store


def test_put_get_basic_bytes() -> None:
    store = EphemeralStore()
    store.put("sess1", "ck", b"\x01" * 32)
    assert store.get("sess1", "ck") == b"\x01" * 32


def test_put_get_string_returns_str() -> None:
    store = EphemeralStore()
    store.put("sess1", "nickname", "Buddy")
    out = store.get("sess1", "nickname")
    assert out == "Buddy"
    assert isinstance(out, str)


def test_get_missing_returns_none() -> None:
    store = EphemeralStore()
    assert store.get("nope", "nope") is None
    store.put("sess1", "a", b"x")
    assert store.get("sess1", "missing") is None


def test_keys_returns_field_names() -> None:
    store = EphemeralStore()
    store.put("sess1", "a", b"x")
    store.put("sess1", "b", b"y")
    assert set(store.keys("sess1")) == {"a", "b"}
    assert store.keys("does-not-exist") == []


def test_purge_session_zeros_underlying_bytearray_for_bytes() -> None:
    store = EphemeralStore()
    raw = b"sensitive_child_key_material!"
    store.put("sess1", "ck", raw)
    stored = store._sessions["sess1"]["ck"].storage
    assert bytes(stored) == raw

    store.purge_session("sess1")

    assert bytes(stored) == b"\x00" * len(raw)
    assert store.get("sess1", "ck") is None
    assert store.keys("sess1") == []


def test_purge_session_zeros_underlying_bytearray_for_string() -> None:
    store = EphemeralStore()
    store.put("sess1", "nick", "secret")
    stored = store._sessions["sess1"]["nick"].storage
    assert bytes(stored) == b"secret"

    store.purge_session("sess1")

    assert bytes(stored) == b"\x00" * len("secret")


def test_overwrite_zeros_old_storage_in_place() -> None:
    store = EphemeralStore()
    store.put("sess1", "k", b"first")
    old = store._sessions["sess1"]["k"].storage
    store.put("sess1", "k", b"second")
    assert bytes(old) == b"\x00" * 5
    assert store.get("sess1", "k") == b"second"


def test_purge_session_for_unknown_id_is_noop() -> None:
    store = EphemeralStore()
    store.purge_session("never-existed")  # must not raise


def test_ttl_expiry_returns_none_after_deadline() -> None:
    store = EphemeralStore()
    store.put("sess1", "ck", b"x" * 32, ttl_s=1)
    assert store.get("sess1", "ck") == b"x" * 32
    time.sleep(1.1)
    assert store.get("sess1", "ck") is None


def test_purge_expired_returns_count_and_only_drops_expired() -> None:
    store = EphemeralStore()
    store.put("sess1", "soon", b"a", ttl_s=1)
    store.put("sess1", "later", b"b", ttl_s=60)
    time.sleep(1.1)
    purged = store.purge_expired()
    assert purged == 1
    assert store.get("sess1", "later") == b"b"
    assert store.get("sess1", "soon") is None


def test_del_finalizer_purges_without_exception() -> None:
    store = EphemeralStore()
    store.put("sess1", "ck", b"x" * 16)
    # Capture a reference outside the store so we can check zeroing.
    stored = store._sessions["sess1"]["ck"].storage
    del store
    # Even if __del__ ran during GC, the bytearray we still hold should be
    # zeroed -- we can only assert when CPython is using refcount GC, which
    # is the default. Call gc explicitly to make the test deterministic.
    import gc

    gc.collect()
    assert bytes(stored) == b"\x00" * 16


def test_get_ephemeral_store_is_singleton() -> None:
    a = get_ephemeral_store()
    b = get_ephemeral_store()
    assert a is b
