"""Key wrapping / unwrapping + pluggable :class:`KekProvider`.

Two distinct wrapping paths live here:

1. **Passphrase wrap (parent dashboard, zero-knowledge path):**
   ``passphrase + salt`` --PBKDF2-SHA256(600K)--> ``wrapping_key`` --AES-GCM-->
   wraps the parent Master Key (MK). MK then wraps each Child Key (CK).
   The server never sees the passphrase or MK.

2. **KEK wrap (kid runtime grant path):**
   The server holds a 32-byte KEK (env, KMS, Vault). When a parent issues a
   Kid Access Grant, the browser unwraps CK locally and re-wraps it under
   the server KEK; the backend stores the resulting blob in
   ``kid_access_grants.wrapped_child_key_kek``. On child-session start the
   backend uses the KEK to load CK into :class:`EphemeralStore` for the
   life of that one session.

Logging policy: never log keys, passphrases, salts, ciphertext, or nonces.
"""

from __future__ import annotations

import base64
import os
from typing import Protocol

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from models.encryption_models import WrappedKeyMaterial
from utils.config import get_settings
from utils.logger import get_logger

logger = get_logger(__name__)

KEY_BYTES = 32
NONCE_BYTES = 12
SALT_BYTES = 16
DEFAULT_PBKDF2_ITERATIONS = 600_000
KEK_VERSION = 1


class KekProvider(Protocol):
    """Abstraction over the server KEK source.

    Implementations: :class:`EnvKekProvider` (MVP), AWS KMS, HashiCorp Vault.
    Always wraps with AES-256-GCM and exposes a monotonic ``version`` int so
    ciphertext can identify which KEK it was wrapped with.
    """

    version: int

    def wrap(self, key: bytes) -> tuple[bytes, bytes]:
        """Wrap ``key`` under the KEK. Returns ``(ciphertext, nonce)``."""
        ...

    def unwrap(self, ciphertext: bytes, nonce: bytes) -> bytes:
        """Unwrap a previously wrapped key. Raises on tag failure."""
        ...


class EnvKekProvider:
    """KEK provider that reads a 32-byte key from ``SERVER_KEK_BASE64``.

    For MVP only. In production, swap to a KMS-backed implementation that
    keeps the KEK in an HSM. This class never logs the KEK and zeroes no
    intermediate buffers because the cryptography library owns the key
    after construction.
    """

    version: int = KEK_VERSION

    def __init__(self) -> None:
        kek_b64 = get_settings().server_kek_base64
        if not kek_b64:
            raise RuntimeError(
                "SERVER_KEK_BASE64 is empty -- set it to a base64-encoded 32-byte key"
            )
        try:
            kek = base64.b64decode(kek_b64, validate=True)
        except (ValueError, TypeError) as exc:
            raise RuntimeError("SERVER_KEK_BASE64 is not valid base64") from exc
        if len(kek) != KEY_BYTES:
            raise RuntimeError(
                f"SERVER_KEK_BASE64 must decode to {KEY_BYTES} bytes, got {len(kek)}"
            )
        self._aesgcm = AESGCM(kek)

    def wrap(self, key: bytes) -> tuple[bytes, bytes]:
        if len(key) != KEY_BYTES:
            raise ValueError(f"key to wrap must be {KEY_BYTES} bytes, got {len(key)}")
        nonce = os.urandom(NONCE_BYTES)
        ciphertext = self._aesgcm.encrypt(nonce, key, associated_data=None)
        return ciphertext, nonce

    def unwrap(self, ciphertext: bytes, nonce: bytes) -> bytes:
        return self._aesgcm.decrypt(nonce, ciphertext, associated_data=None)


_kek_provider: KekProvider | None = None


def get_kek_provider() -> KekProvider:
    """Return the process-wide :class:`KekProvider` singleton.

    Tests can monkey-patch the module attribute ``_kek_provider`` or call
    :func:`_reset_kek_provider_for_tests`.
    """
    global _kek_provider
    if _kek_provider is None:
        _kek_provider = EnvKekProvider()
    return _kek_provider


def _reset_kek_provider_for_tests() -> None:
    """Drop the cached provider so the next call rebuilds it. Tests only."""
    global _kek_provider
    _kek_provider = None


def derive_wrapping_key(
    passphrase: str,
    salt: bytes,
    iterations: int = DEFAULT_PBKDF2_ITERATIONS,
) -> bytes:
    """PBKDF2-HMAC-SHA256(passphrase, salt) -> 32-byte AES key.

    Deterministic for a given ``(passphrase, salt, iterations)`` triple.
    """
    if len(salt) < SALT_BYTES:
        raise ValueError(f"salt must be at least {SALT_BYTES} bytes")
    if iterations < 1:
        raise ValueError("iterations must be >= 1")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=KEY_BYTES,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def wrap_master_key_with_passphrase(
    master_key: bytes,
    passphrase: str,
    iterations: int = DEFAULT_PBKDF2_ITERATIONS,
) -> WrappedKeyMaterial:
    """Generate fresh 16-byte salt, derive wrapping key, AES-GCM wrap MK."""
    if len(master_key) != KEY_BYTES:
        raise ValueError(f"master_key must be {KEY_BYTES} bytes, got {len(master_key)}")
    salt = os.urandom(SALT_BYTES)
    wrapping_key = derive_wrapping_key(passphrase, salt, iterations)
    nonce = os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(wrapping_key).encrypt(nonce, master_key, associated_data=None)
    logger.info(
        "wrap_master_key_with_passphrase",
        extra={"op": "wrap_mk", "kdf_iterations": iterations, "size_out": len(ciphertext)},
    )
    return WrappedKeyMaterial(
        wrapped_master_key=ciphertext,
        wrapped_master_key_nonce=nonce,
        salt=salt,
        kdf_iterations=iterations,
    )


def unwrap_master_key_with_passphrase(
    material: WrappedKeyMaterial, passphrase: str
) -> bytes:
    """Re-derive the wrapping key from the stored salt+iters and unwrap MK.

    Raises :class:`cryptography.exceptions.InvalidTag` on a wrong passphrase
    (this is the auth signal -- caller maps it to a 401).
    """
    wrapping_key = derive_wrapping_key(
        passphrase, material.salt, material.kdf_iterations
    )
    return AESGCM(wrapping_key).decrypt(
        material.wrapped_master_key_nonce,
        material.wrapped_master_key,
        associated_data=None,
    )


def wrap_child_key_with_master(
    child_key: bytes, master_key: bytes
) -> tuple[bytes, bytes]:
    """AES-GCM wrap CK under MK. Returns ``(ciphertext, nonce)``."""
    if len(child_key) != KEY_BYTES:
        raise ValueError(f"child_key must be {KEY_BYTES} bytes, got {len(child_key)}")
    if len(master_key) != KEY_BYTES:
        raise ValueError(f"master_key must be {KEY_BYTES} bytes, got {len(master_key)}")
    nonce = os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(master_key).encrypt(nonce, child_key, associated_data=None)
    return ciphertext, nonce


def unwrap_child_key_with_master(
    ciphertext: bytes, nonce: bytes, master_key: bytes
) -> bytes:
    """AES-GCM unwrap CK under MK. Raises ``InvalidTag`` on tamper / wrong MK."""
    if len(master_key) != KEY_BYTES:
        raise ValueError(f"master_key must be {KEY_BYTES} bytes, got {len(master_key)}")
    return AESGCM(master_key).decrypt(nonce, ciphertext, associated_data=None)


def issue_grant(child_key: bytes) -> tuple[bytes, bytes, int]:
    """Wrap CK under the server KEK. Returns ``(ciphertext, nonce, version)``.

    Used when the parent dashboard mints a Kid Access Grant; the resulting
    blob persists in ``kid_access_grants.wrapped_child_key_kek``.
    """
    provider = get_kek_provider()
    ciphertext, nonce = provider.wrap(child_key)
    logger.info(
        "issue_grant",
        extra={"op": "issue_grant", "kek_version": provider.version, "size_out": len(ciphertext)},
    )
    return ciphertext, nonce, provider.version


def open_grant(ciphertext: bytes, nonce: bytes, kek_version: int) -> bytes:
    """Unwrap CK using the current server KEK.

    Raises :class:`ValueError` if the grant was wrapped with a different KEK
    version than the active provider's version (caller should treat that as
    "grant expired" and force a re-issue).
    """
    provider = get_kek_provider()
    if kek_version != provider.version:
        raise ValueError(
            f"KEK version mismatch: grant uses v{kek_version}, server has v{provider.version}"
        )
    plaintext = provider.unwrap(ciphertext, nonce)
    logger.info(
        "open_grant",
        extra={"op": "open_grant", "kek_version": kek_version},
    )
    return plaintext
