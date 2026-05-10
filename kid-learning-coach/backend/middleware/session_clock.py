"""Server-side child-session expiry enforcement.

Every chat HTTP route + the WS handshake calls
:func:`validate_child_session_active` to check the live ``child_sessions``
row before accepting input. We can't trust the JWT alone because the parent
may have killed the session between requests.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from models.db_models import ChildSession
from utils.jwt_helpers import ChildClaims


def _now() -> datetime:
    return datetime.now(UTC)


async def validate_child_session_active(
    jwt_claims: ChildClaims, db: AsyncSession
) -> int:
    """Return ``remaining_seconds`` for the live session.

    Raises ``HTTPException(403)`` when:
    - the row is missing
    - ``ended_at`` is set or ``end_reason`` is set
    - ``ends_at`` is in the past
    """
    sess = await db.get(ChildSession, uuid.UUID(jwt_claims.child_session_id))
    if sess is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Session not found.",
        )
    if sess.ended_at is not None or sess.end_reason is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Session already ended.",
        )
    now = _now()
    if sess.ends_at <= now:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Session time is up.",
        )
    delta = sess.ends_at - now
    return max(int(delta.total_seconds()), 0)
