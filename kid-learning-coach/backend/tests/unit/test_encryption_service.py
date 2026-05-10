"""Unit tests for ``services.encryption_service``.

Covers TA-1 / DA-4 acceptance criteria from playbook §V:
- encrypt -> decrypt roundtrip identical
- 1000 sequential encryptions produce 1000 unique nonces
- tampered ciphertext / nonce raises ``InvalidTag``
- binary roundtrip works for non-UTF-8 bytes
- file roundtrip works for a 1MB image-shaped blob
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag

from models.encryption_models import EncryptedPayload
from services.encryption_service import (
    KEY_BYTES,
    NONCE_BYTES,
    decrypt_bytes,
    decrypt_file_from_path,
    decrypt_text,
    encrypt_bytes,
    encrypt_file_to_path,
    encrypt_text,
    generate_data_key,
)


def test_generate_data_key_is_32_bytes_and_unique() -> None:
    a = generate_data_key()
    b = generate_data_key()
    assert len(a) == KEY_BYTES == 32
    assert len(b) == 32
    assert a != b


def test_encrypt_decrypt_roundtrip_returns_identical_plaintext() -> None:
    key = generate_data_key()
    plaintext = b"hello, kid learning coach"
    payload = encrypt_bytes(plaintext, key)
    assert decrypt_bytes(payload, key) == plaintext


def test_text_roundtrip_handles_unicode() -> None:
    key = generate_data_key()
    text = "Hello, \u4f60\u597d, \U0001f98a"  # "你好, 🦊"
    payload = encrypt_text(text, key)
    assert decrypt_text(payload, key) == text


def test_1000_sequential_encryptions_produce_unique_nonces() -> None:
    key = generate_data_key()
    nonces: set[bytes] = set()
    for _ in range(1000):
        payload = encrypt_bytes(b"identical plaintext", key)
        assert len(payload.nonce) == NONCE_BYTES
        nonces.add(payload.nonce)
    assert len(nonces) == 1000


def test_tampered_ciphertext_raises_invalid_tag() -> None:
    key = generate_data_key()
    payload = encrypt_bytes(b"super secret", key)
    bad = bytearray(payload.ciphertext)
    bad[0] ^= 0x01
    tampered = EncryptedPayload(ciphertext=bytes(bad), nonce=payload.nonce)
    with pytest.raises(InvalidTag):
        decrypt_bytes(tampered, key)


def test_tampered_nonce_raises_invalid_tag() -> None:
    key = generate_data_key()
    payload = encrypt_bytes(b"super secret", key)
    bad = bytearray(payload.nonce)
    bad[0] ^= 0x01
    tampered = EncryptedPayload(ciphertext=payload.ciphertext, nonce=bytes(bad))
    with pytest.raises(InvalidTag):
        decrypt_bytes(tampered, key)


def test_wrong_key_raises_invalid_tag() -> None:
    payload = encrypt_bytes(b"hello", generate_data_key())
    with pytest.raises(InvalidTag):
        decrypt_bytes(payload, generate_data_key())


def test_binary_roundtrip_for_non_utf8_random_bytes() -> None:
    key = generate_data_key()
    blob = os.urandom(50_000)
    payload = encrypt_bytes(blob, key)
    assert decrypt_bytes(payload, key) == blob


def test_file_roundtrip_1mb_blob(tmp_path: Path) -> None:
    key = generate_data_key()
    blob = os.urandom(1_000_000)  # ~1MB image-shaped payload
    dest = tmp_path / "homework.jpg.enc"

    encrypt_file_to_path(blob, key, dest)

    assert dest.exists()
    on_disk = dest.read_bytes()
    # File layout = nonce(12) || ciphertext_with_tag
    assert len(on_disk) == NONCE_BYTES + len(blob) + 16
    assert on_disk[:NONCE_BYTES] != blob[:NONCE_BYTES]  # nonce, not plaintext

    recovered = decrypt_file_from_path(dest, key)
    assert recovered == blob


def test_file_decrypt_rejects_truncated_blob(tmp_path: Path) -> None:
    src = tmp_path / "broken.enc"
    src.write_bytes(b"\x00" * 4)
    with pytest.raises(ValueError):
        decrypt_file_from_path(src, generate_data_key())


def test_invalid_key_length_raises_value_error() -> None:
    with pytest.raises(ValueError):
        encrypt_bytes(b"x", b"\x00" * 16)
    payload = encrypt_bytes(b"x", b"\x00" * 32)
    with pytest.raises(ValueError):
        decrypt_bytes(payload, b"\x00" * 16)
