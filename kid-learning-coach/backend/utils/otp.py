"""OTP generation and constant-time verification helpers.

We never persist plaintext OTPs. ``hash_otp`` is the only value that hits
storage. ``constant_time_equals`` wraps :func:`hmac.compare_digest` so callers
read intent.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

OTP_LENGTH = 6


def generate_otp() -> str:
    """Generate a uniformly-random ``OTP_LENGTH``-digit numeric code."""
    upper = 10**OTP_LENGTH
    return f"{secrets.randbelow(upper):0{OTP_LENGTH}d}"


def hash_otp(code: str) -> str:
    """Return SHA-256 hex digest of the OTP. Plaintext is never persisted."""
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    """Constant-time equality check for two strings."""
    return hmac.compare_digest(a, b)
