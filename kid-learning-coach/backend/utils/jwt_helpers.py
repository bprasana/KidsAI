"""JWT issue / decode helpers for parent and child sessions.

JWTs carry only hashed identifiers — never the raw email or child link nonce.
The ``jti`` claim is the unique session id checked against the DB on every
request so revocation works.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from jose import JWTError, jwt

from utils.config import get_settings
from utils.logger import hash_id

Role = Literal["parent", "child"]


class JwtValidationError(Exception):
    """Raised when a JWT is invalid, expired, or has the wrong role."""


@dataclass(frozen=True)
class ParentClaims:
    parent_id: str
    parent_id_hash: str
    jti: str
    expires_at: datetime
    role: Literal["parent"] = "parent"


@dataclass(frozen=True)
class ChildClaims:
    child_id: str
    child_session_id: str
    jti: str
    expires_at: datetime
    role: Literal["child"] = "child"


def _now() -> datetime:
    return datetime.now(UTC)


def issue_parent_jwt(parent_id: str, jti: str, ttl_hours: int) -> tuple[str, datetime]:
    """Issue a parent JWT. Encodes only ``hash_id(parent_id)`` plus ``jti``."""
    settings = get_settings()
    expires_at = _now() + timedelta(hours=ttl_hours)
    payload = {
        "sub": hash_id(parent_id),
        "jti": jti,
        "role": "parent",
        "iat": int(_now().timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, expires_at


def issue_child_jwt(
    child_id: str, child_session_id: str, jti: str, ttl_minutes: int
) -> tuple[str, datetime]:
    """Issue a child-session JWT. Encodes only hashed identifiers."""
    settings = get_settings()
    expires_at = _now() + timedelta(minutes=ttl_minutes)
    payload = {
        "sub": hash_id(child_id),
        "csid": hash_id(child_session_id),
        "jti": jti,
        "role": "child",
        "iat": int(_now().timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, expires_at


def decode_jwt(token: str, expected_role: Role) -> dict[str, Any]:
    """Decode + validate a JWT. Raises :class:`JwtValidationError` on failure."""
    settings = get_settings()
    try:
        decoded = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
        )
    except JWTError as exc:
        raise JwtValidationError("invalid_token") from exc
    if not isinstance(decoded, dict):
        raise JwtValidationError("invalid_payload")
    claims: dict[str, Any] = decoded
    if claims.get("role") != expected_role:
        raise JwtValidationError("wrong_role")
    if "jti" not in claims:
        raise JwtValidationError("missing_jti")
    return claims
