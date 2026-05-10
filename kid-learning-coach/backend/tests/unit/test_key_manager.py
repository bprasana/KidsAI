"""Unit tests for ``services.key_manager``.

Covers the wrap/unwrap roundtrips for both the parent-passphrase path and
the server-KEK grant path, plus the ``EnvKekProvider`` configuration guards.

The conftest at ``backend/tests/conftest.py`` pre-seeds ``SERVER_KEK_BASE64``
to base64(32 zero bytes), so the default :class:`EnvKekProvider` works in
this test process without a real production KEK.
"""

from __future__ import annotations

import base64
import os

import pytest
from cryptography.exceptions import InvalidTag

from services import key_manager as km
from utils.config import get_settings


@pytest.fixture(autouse=True)
def _reset_kek() -> None:
    """Drop the cached KEK provider before each test."""
    km._reset_kek_provider_for_tests()


def test_pbkdf2_derivation_is_deterministic() -> None:
    salt = b"\x01" * 16
    a = km.derive_wrapping_key("hunter2", salt, iterations=10_000)
    b = km.derive_wrapping_key("hunter2", salt, iterations=10_000)
    assert a == b
    assert len(a) == 32


def test_pbkdf2_differs_for_different_passphrase() -> None:
    salt = b"\x01" * 16
    a = km.derive_wrapping_key("right", salt, iterations=10_000)
    b = km.derive_wrapping_key("wrong", salt, iterations=10_000)
    assert a != b


def test_pbkdf2_differs_for_different_salt() -> None:
    a = km.derive_wrapping_key("p", b"\x01" * 16, iterations=10_000)
    b = km.derive_wrapping_key("p", b"\x02" * 16, iterations=10_000)
    assert a != b


def test_pbkdf2_rejects_short_salt() -> None:
    with pytest.raises(ValueError):
        km.derive_wrapping_key("p", b"\x00" * 8, iterations=10_000)


def test_wrap_unwrap_master_key_roundtrip() -> None:
    mk = os.urandom(32)
    material = km.wrap_master_key_with_passphrase(mk, "p@ssphrase!", iterations=10_000)
    assert len(material.salt) == 16
    assert material.kdf_iterations == 10_000
    assert len(material.wrapped_master_key_nonce) == 12
    out = km.unwrap_master_key_with_passphrase(material, "p@ssphrase!")
    assert out == mk


def test_wrap_master_key_uses_fresh_salt_per_call() -> None:
    mk = os.urandom(32)
    a = km.wrap_master_key_with_passphrase(mk, "x", iterations=10_000)
    b = km.wrap_master_key_with_passphrase(mk, "x", iterations=10_000)
    assert a.salt != b.salt
    assert a.wrapped_master_key_nonce != b.wrapped_master_key_nonce


def test_unwrap_master_key_wrong_passphrase_raises_invalid_tag() -> None:
    mk = os.urandom(32)
    material = km.wrap_master_key_with_passphrase(mk, "right", iterations=10_000)
    with pytest.raises(InvalidTag):
        km.unwrap_master_key_with_passphrase(material, "wrong")


def test_wrap_master_key_rejects_wrong_size_key() -> None:
    with pytest.raises(ValueError):
        km.wrap_master_key_with_passphrase(b"\x00" * 16, "p", iterations=10_000)


def test_wrap_unwrap_child_key_with_master_roundtrip() -> None:
    mk = os.urandom(32)
    ck = os.urandom(32)
    ciphertext, nonce = km.wrap_child_key_with_master(ck, mk)
    assert len(nonce) == 12
    out = km.unwrap_child_key_with_master(ciphertext, nonce, mk)
    assert out == ck


def test_unwrap_child_key_with_wrong_master_raises_invalid_tag() -> None:
    ciphertext, nonce = km.wrap_child_key_with_master(os.urandom(32), os.urandom(32))
    with pytest.raises(InvalidTag):
        km.unwrap_child_key_with_master(ciphertext, nonce, os.urandom(32))


def test_issue_open_grant_roundtrip() -> None:
    ck = os.urandom(32)
    ciphertext, nonce, version = km.issue_grant(ck)
    assert version == km.KEK_VERSION == 1
    assert len(nonce) == 12
    assert km.open_grant(ciphertext, nonce, version) == ck


def test_open_grant_version_mismatch_raises() -> None:
    ciphertext, nonce, version = km.issue_grant(os.urandom(32))
    with pytest.raises(ValueError, match="KEK version mismatch"):
        km.open_grant(ciphertext, nonce, version + 1)


def test_env_kek_provider_empty_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SERVER_KEK_BASE64", "")
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="SERVER_KEK_BASE64 is empty"):
            km.EnvKekProvider()
    finally:
        get_settings.cache_clear()


def test_env_kek_provider_wrong_length_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SERVER_KEK_BASE64", base64.b64encode(b"\x00" * 16).decode())
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="32 bytes"):
            km.EnvKekProvider()
    finally:
        get_settings.cache_clear()


def test_env_kek_provider_invalid_base64_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SERVER_KEK_BASE64", "!!!not-base64!!!")
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="not valid base64"):
            km.EnvKekProvider()
    finally:
        get_settings.cache_clear()


def test_get_kek_provider_returns_singleton() -> None:
    a = km.get_kek_provider()
    b = km.get_kek_provider()
    assert a is b
