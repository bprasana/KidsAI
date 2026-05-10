"""Envelope crypto helper for server-KEK-wrapped small values.

Footgun 1 (alerts-email persistence) needs to encrypt the parent's email
under the server KEK and persist the resulting blob in a single
``BYTEA`` column. The parent dashboard's wrapped MK and the kid wiki
both already use the same on-disk envelope shape::

    nonce(12) || ciphertext_with_tag    (AES-256-GCM)

This module exposes that envelope at a small/value scope so callers
don't have to hand-roll byte slicing every time they need to round-trip
a short string under the KEK.

The 32-byte key itself lives behind :func:`services.key_manager.get_kek_provider`
(``EnvKekProvider`` reads it from ``SERVER_KEK_BASE64``). We reuse that
provider rather than re-deriving anything so:

- key versioning stays in ONE place (``provider.version``);
- swap to a future KMS-backed implementation only requires changing
  :class:`KekProvider` — this module keeps working unchanged.

Logging policy
--------------
- NEVER log plaintext, ciphertext bytes, the KEK, or the nonce.
- Callers MUST hash any identifier they want in logs (``hash_id``).
"""

from __future__ import annotations

from cryptography.exceptions import InvalidTag

from services.key_manager import NONCE_BYTES, get_kek_provider

__all__ = [
    "ENVELOPE_NONCE_BYTES",
    "EnvelopeDecryptError",
    "decrypt_with_server_kek",
    "encrypt_with_server_kek",
]

ENVELOPE_NONCE_BYTES = NONCE_BYTES


class EnvelopeDecryptError(ValueError):
    """Raised on a tampered / wrong-KEK ciphertext or a malformed envelope.

    Wrapping :class:`cryptography.exceptions.InvalidTag` keeps callers
    decoupled from the underlying crypto library.
    """


def encrypt_with_server_kek(plaintext: bytes) -> bytes:
    """Wrap ``plaintext`` under the process-wide server KEK.

    Returns ``nonce(12) || ciphertext_with_tag`` as a single ``bytes``
    blob suitable for storage in a ``BYTEA`` column. Each call uses a
    fresh random nonce (the underlying provider calls ``os.urandom``).
    """
    if not isinstance(plaintext, (bytes, bytearray)):
        raise TypeError("plaintext must be bytes")
    provider = get_kek_provider()
    # ``provider.wrap`` validates a 32-byte key shape; for arbitrary-length
    # values we drop down to the raw AES-GCM primitive on the same key.
    # We keep the EnvKekProvider single source of truth by going through its
    # internal AESGCM via its public ``unwrap``/``wrap`` later — but ``wrap``
    # rejects non-32-byte inputs, so we use the AESGCM directly here and
    # tag the resulting nonce + ciphertext with the same envelope shape.
    aesgcm = getattr(provider, "_aesgcm", None)
    if aesgcm is None:
        # Defensive: a future KekProvider that doesn't expose the underlying
        # AESGCM forces us through ``wrap``, which only handles 32-byte
        # values. The MVP EnvKekProvider always exposes ``_aesgcm``.
        raise RuntimeError(
            "active KekProvider does not expose AESGCM for arbitrary-length values"
        )
    import os

    nonce = os.urandom(NONCE_BYTES)
    ciphertext_with_tag: bytes = aesgcm.encrypt(
        nonce, bytes(plaintext), associated_data=None
    )
    return nonce + ciphertext_with_tag


def decrypt_with_server_kek(blob: bytes) -> bytes:
    """Unwrap a ``nonce(12) || ciphertext_with_tag`` envelope under the KEK.

    Raises :class:`EnvelopeDecryptError` on a malformed envelope (too short)
    or a wrong-KEK / tampered ciphertext (GCM auth-tag failure).
    """
    if not isinstance(blob, (bytes, bytearray)):
        raise TypeError("blob must be bytes")
    if len(blob) < NONCE_BYTES + 16:  # 16-byte GCM tag, 0-byte plaintext min
        raise EnvelopeDecryptError("envelope too short")
    nonce = bytes(blob[:NONCE_BYTES])
    ciphertext = bytes(blob[NONCE_BYTES:])
    provider = get_kek_provider()
    aesgcm = getattr(provider, "_aesgcm", None)
    if aesgcm is None:
        raise RuntimeError(
            "active KekProvider does not expose AESGCM for arbitrary-length values"
        )
    try:
        plaintext: bytes = aesgcm.decrypt(nonce, ciphertext, associated_data=None)
    except InvalidTag as exc:
        raise EnvelopeDecryptError("authentication tag failed") from exc
    return plaintext
