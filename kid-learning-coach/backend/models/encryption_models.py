"""Pydantic models for AES-256-GCM payloads, wrapped keys, and grants.

These types are the wire/storage shapes used by the encryption service, the
key manager, and the auth/grant routes. They intentionally hold raw `bytes`
fields so the alembic ``LargeBinary`` columns can be populated directly.

No model contains plaintext content, passphrases, or unwrapped keys.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class EncryptedPayload(BaseModel):
    """A single AES-256-GCM ciphertext and its 96-bit nonce.

    The 16-byte GCM authentication tag is appended to ``ciphertext`` (the
    standard layout produced by ``cryptography.hazmat`` ``AESGCM.encrypt``).
    """

    model_config = ConfigDict(frozen=True)

    ciphertext: bytes
    nonce: bytes


class WrappedKey(BaseModel):
    """Polymorphic wrapped-key envelope.

    Used for both passphrase-derived wraps (``salt`` and ``kdf_iterations``
    populated) and server-KEK wraps (``kek_version`` populated). Exactly one
    of those two flavors is set at a time.
    """

    model_config = ConfigDict(frozen=True)

    ciphertext: bytes
    nonce: bytes
    salt: bytes | None = None
    kdf_iterations: int | None = None
    kek_version: int | None = None


class WrappedKeyMaterial(BaseModel):
    """Output of wrapping a Master Key under a passphrase-derived key.

    Maps 1:1 to the ``parents`` columns: ``wrapped_master_key``,
    ``wrapped_master_key_nonce``, ``kdf_salt``, ``kdf_iterations``.
    """

    model_config = ConfigDict(frozen=True)

    wrapped_master_key: bytes
    wrapped_master_key_nonce: bytes
    salt: bytes
    kdf_iterations: int


class KidAccessGrantPayload(BaseModel):
    """Server-persistable Kid Access Grant.

    Maps 1:1 to ``kid_access_grants`` columns. The wrapped child key is
    AES-GCM ciphertext under the server KEK; the backend can unwrap it
    only at child-session start, into ``EphemeralStore``, and purges on end.
    """

    model_config = ConfigDict(frozen=True)

    child_id: str
    wrapped_child_key_kek: bytes
    wrapped_child_key_kek_nonce: bytes
    kek_version: int
    expires_at: datetime
