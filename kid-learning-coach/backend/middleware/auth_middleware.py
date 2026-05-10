"""FastAPI ``Depends`` helpers that authenticate parent / child JWTs.

Both helpers return PII-free dataclass claims. ``jti`` is checked against the
DB on every request so revocation works (parent kill-switch, expired session,
revoked manually). Any failure raises ``HTTPException`` with status 401.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from services.auth_service import (
    get_child_session_by_jti,
    get_parent_session_by_jti,
)
from utils.db import get_db
from utils.jwt_helpers import (
    ChildClaims,
    JwtValidationError,
    ParentClaims,
    decode_jwt,
)
from utils.logger import get_logger

log = get_logger(__name__)

_BEARER = "Bearer "


def _extract_token(authorization: str) -> str:
    if not authorization or not authorization.startswith(_BEARER):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or malformed Authorization header.",
        )
    return authorization[len(_BEARER):].strip()


def _now() -> datetime:
    return datetime.now(UTC)


async def require_parent_jwt(
    authorization: str = Header(..., alias="Authorization"),
    db: AsyncSession = Depends(get_db),
) -> ParentClaims:
    """Validate a parent JWT and return PII-free claims."""
    token = _extract_token(authorization)
    try:
        claims = decode_jwt(token, "parent")
    except JwtValidationError:
        raise HTTPException(status_code=401, detail="Invalid or expired token.") from None
    sess = await get_parent_session_by_jti(claims["jti"], db)
    if sess is None or sess.revoked_at is not None or sess.expires_at <= _now():
        raise HTTPException(status_code=401, detail="Session not active.")
    return ParentClaims(
        parent_id=str(sess.parent_id),
        parent_id_hash=str(claims.get("sub", "")),
        jti=claims["jti"],
        expires_at=sess.expires_at,
    )


async def require_child_jwt(
    authorization: str = Header(..., alias="Authorization"),
    db: AsyncSession = Depends(get_db),
) -> ChildClaims:
    """Validate a child JWT and return PII-free claims."""
    token = _extract_token(authorization)
    try:
        claims = decode_jwt(token, "child")
    except JwtValidationError:
        raise HTTPException(status_code=401, detail="Invalid or expired token.") from None
    sess = await get_child_session_by_jti(claims["jti"], db)
    if (
        sess is None
        or sess.ended_at is not None
        or sess.ends_at <= _now()
    ):
        raise HTTPException(status_code=401, detail="Session not active.")
    return ChildClaims(
        child_id=str(sess.child_id),
        child_session_id=str(sess.id),
        jti=claims["jti"],
        expires_at=sess.ends_at,
    )
