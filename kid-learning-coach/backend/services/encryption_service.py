"""AES-256-GCM crypto primitives.

This module is intentionally tiny and stateless: every public function takes
its key as an argument and returns either an :class:`EncryptedPayload` or raw
plaintext bytes. Keys are never read from disk, env, or settings here -- key
sourcing belongs in :mod:`services.key_manager`.

Logging policy (per playbook III/DA-4 + VA-1):
- never log plaintext, ciphertext bytes, keys, or nonces
- log only operation name and byte sizes
- use ``utils.logger.get_logger`` (PII-redacting JSON formatter)
"""

from __future__ import annotations

import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from models.encryption_models import EncryptedPayload
from utils.logger import get_logger

logger = get_logger(__name__)

KEY_BYTES = 32      # AES-256
NONCE_BYTES = 12    # 96-bit GCM nonce (NIST-recommended)
TAG_BYTES = 16      # GCM authentication tag (appended to ciphertext)


def generate_data_key() -> bytes:
    """Return 32 cryptographically random bytes, suitable for AES-256."""
    return os.urandom(KEY_BYTES)


def _validate_key(key: bytes) -> None:
    if len(key) != KEY_BYTES:
        raise ValueError(f"AES-256 key must be {KEY_BYTES} bytes, got {len(key)}")


def encrypt_bytes(plaintext: bytes, key: bytes) -> EncryptedPayload:
    """Encrypt ``plaintext`` under ``key`` with a fresh 96-bit random nonce.

    The returned ``ciphertext`` already includes the 16-byte GCM tag at its
    tail (this is the format ``cryptography.hazmat`` AESGCM produces).
    """
    _validate_key(key)
    nonce = os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, associated_data=None)
    logger.debug(
        "encrypt_bytes",
        extra={"op": "encrypt", "size_in": len(plaintext), "size_out": len(ciphertext)},
    )
    return EncryptedPayload(ciphertext=ciphertext, nonce=nonce)


def decrypt_bytes(payload: EncryptedPayload, key: bytes) -> bytes:
    """Verify the GCM tag and return plaintext.

    Raises :class:`cryptography.exceptions.InvalidTag` if the ciphertext,
    nonce, tag, or key are wrong/tampered.
    """
    _validate_key(key)
    plaintext = AESGCM(key).decrypt(payload.nonce, payload.ciphertext, associated_data=None)
    logger.debug(
        "decrypt_bytes",
        extra={"op": "decrypt", "size_in": len(payload.ciphertext), "size_out": len(plaintext)},
    )
    return plaintext


def encrypt_text(text: str, key: bytes) -> EncryptedPayload:
    """UTF-8 encode then AES-GCM encrypt."""
    return encrypt_bytes(text.encode("utf-8"), key)


def decrypt_text(payload: EncryptedPayload, key: bytes) -> str:
    """AES-GCM decrypt then UTF-8 decode."""
    return decrypt_bytes(payload, key).decode("utf-8")


def encrypt_file_to_path(plaintext: bytes, key: bytes, dest: Path) -> None:
    """Encrypt and write ``nonce(12) || ciphertext_with_tag`` to ``dest``.

    The write is atomic via a sibling ``.tmp`` file + ``os.replace``. No
    plaintext is ever written to disk.
    """
    payload = encrypt_bytes(plaintext, key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    blob = payload.nonce + payload.ciphertext
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, dest)
    logger.info(
        "encrypt_file_to_path",
        extra={"op": "encrypt_file", "size_in": len(plaintext), "size_out": len(blob)},
    )


def decrypt_file_from_path(src: Path, key: bytes) -> bytes:
    """Read a ``nonce || ct||tag`` blob from disk and return plaintext."""
    blob = src.read_bytes()
    if len(blob) < NONCE_BYTES + TAG_BYTES:
        raise ValueError("encrypted file too short to contain a nonce+tag")
    nonce = blob[:NONCE_BYTES]
    ciphertext = blob[NONCE_BYTES:]
    plaintext = decrypt_bytes(EncryptedPayload(ciphertext=ciphertext, nonce=nonce), key)
    logger.info(
        "decrypt_file_from_path",
        extra={"op": "decrypt_file", "size_in": len(blob), "size_out": len(plaintext)},
    )
    return plaintext
