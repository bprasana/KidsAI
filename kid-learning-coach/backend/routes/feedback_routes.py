"""Kid-feedback ingest + parent feedback summary (Phase 9.1).

Endpoints:

- ``POST /api/chat/feedback`` (kid JWT) — kid posts a feedback row tied
  to their current child session.
- ``GET /api/dashboard/feedback?child_id=&window_days=`` (parent JWT) —
  parent reads aggregated feedback for one of their own children.

Per-kind ``payload`` shapes:

- ``start_mood`` — ``{"mood": str}`` (e.g. "happy", "tired"). Optional
  ``"note"`` field allowed but should stay short. Logged + counted.
- ``turn_reaction`` — ``{"turn_id": str, "reaction": str}``. ``turn_id``
  is the orchestrator's per-turn id; used for idempotency. ``reaction``
  is e.g. "thumbs_up" / "confused".
- ``end_reflection`` — ``{"rating": int 1..5, "note"?: str}``.

Idempotency:

- For ``turn_reaction`` we de-duplicate within a 30-second window on
  the ``(child_session_id, kind, payload.turn_id)`` triple. This is the
  Phase 8 "React Strict Mode + impure setState" defense applied to the
  backend: the kid frontend may send the same reaction twice if the
  effect runs twice.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from middleware.auth_middleware import require_child_jwt, require_parent_jwt
from models.db_models import Child, KidFeedback
from services.metrics_service import (
    EventTypes,
    ParentFeedbackSummary,
    compute_parent_feedback_summary,
    record_event,
)
from utils.db import get_db
from utils.jwt_helpers import ChildClaims, ParentClaims
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["feedback"])

FeedbackKind = Literal["start_mood", "turn_reaction", "end_reflection"]
_VALID_KINDS: frozenset[str] = frozenset(
    {"start_mood", "turn_reaction", "end_reflection"}
)
_TURN_REACTION_DEDUPE_WINDOW = timedelta(seconds=30)


class ChatFeedbackRequest(BaseModel):
    kind: FeedbackKind
    payload: dict[str, Any] = Field(default_factory=dict)


class ChatFeedbackResponse(BaseModel):
    accepted: bool
    deduplicated: bool = False
    feedback_id: str | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def _validate_payload(kind: str, payload: dict[str, Any]) -> None:
    """Per-kind payload validation. Raises ``HTTPException`` 400 on invalid."""
    if kind == "start_mood":
        mood = payload.get("mood")
        if not isinstance(mood, str) or not mood.strip():
            raise HTTPException(
                status_code=400, detail="start_mood_payload_requires_mood_string"
            )
    elif kind == "turn_reaction":
        turn_id = payload.get("turn_id")
        reaction = payload.get("reaction")
        if not isinstance(turn_id, str) or not turn_id.strip():
            raise HTTPException(
                status_code=400,
                detail="turn_reaction_payload_requires_turn_id_string",
            )
        if not isinstance(reaction, str) or not reaction.strip():
            raise HTTPException(
                status_code=400,
                detail="turn_reaction_payload_requires_reaction_string",
            )
    elif kind == "end_reflection":
        rating = payload.get("rating")
        if not isinstance(rating, int) or not 1 <= rating <= 5:
            raise HTTPException(
                status_code=400,
                detail="end_reflection_payload_requires_rating_1_to_5",
            )


async def _find_recent_turn_reaction(
    db: AsyncSession,
    *,
    child_session_id: uuid.UUID,
    turn_id: str,
) -> KidFeedback | None:
    """Return any matching turn_reaction row inside the dedupe window.

    Filtered Python-side because ``_JSONType`` doesn't expose Postgres'
    JSON path operators on SQLite — see Phase 8 lesson in HANDOFF.md.
    """
    cutoff = _now() - _TURN_REACTION_DEDUPE_WINDOW
    res = await db.execute(
        select(KidFeedback).where(
            and_(
                KidFeedback.child_session_id == child_session_id,
                KidFeedback.kind == "turn_reaction",
                KidFeedback.ts >= cutoff,
            )
        )
    )
    for row in res.scalars().all():
        if (
            isinstance(row.payload_json, dict)
            and str(row.payload_json.get("turn_id", "")) == turn_id
        ):
            return row
    return None


@router.post("/chat/feedback", response_model=ChatFeedbackResponse)
async def post_chat_feedback(
    body: ChatFeedbackRequest,
    claims: ChildClaims = Depends(require_child_jwt),
    db: AsyncSession = Depends(get_db),
) -> ChatFeedbackResponse:
    """Kid posts a feedback row tied to their current child session."""
    if body.kind not in _VALID_KINDS:
        raise HTTPException(status_code=400, detail="invalid_feedback_kind")
    _validate_payload(body.kind, body.payload)

    try:
        child_uuid = uuid.UUID(claims.child_id)
        cs_uuid = uuid.UUID(claims.child_session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid_session_ids") from exc

    if body.kind == "turn_reaction":
        dup = await _find_recent_turn_reaction(
            db,
            child_session_id=cs_uuid,
            turn_id=str(body.payload.get("turn_id", "")),
        )
        if dup is not None:
            log.info(
                "kid_feedback_deduped",
                extra={
                    "child_id_hash": hash_id(claims.child_id),
                    "child_session_id_hash": hash_id(claims.child_session_id),
                    "kind": body.kind,
                },
            )
            return ChatFeedbackResponse(
                accepted=True, deduplicated=True, feedback_id=str(dup.id)
            )

    row = KidFeedback(
        child_session_id=cs_uuid,
        child_id=child_uuid,
        kind=body.kind,
        payload_json=body.payload,
    )
    db.add(row)
    await db.flush()

    try:
        await record_event(
            db,
            EventTypes.KID_FEEDBACK_RECORDED,
            "child",
            child_id=str(child_uuid),
            child_session_id=str(cs_uuid),
            value={"kind": body.kind},
        )
    except Exception as exc:  # noqa: BLE001 — never fail user write on metric write
        log.warning(
            "kid_feedback_metric_write_failed",
            extra={
                "child_id_hash": hash_id(claims.child_id),
                "kind": body.kind,
                "reason": repr(exc)[:120],
            },
        )

    await db.commit()
    log.info(
        "kid_feedback_recorded",
        extra={
            "child_id_hash": hash_id(claims.child_id),
            "child_session_id_hash": hash_id(claims.child_session_id),
            "kind": body.kind,
        },
    )
    return ChatFeedbackResponse(accepted=True, feedback_id=str(row.id))


@router.get("/dashboard/feedback", response_model=ParentFeedbackSummary)
async def get_dashboard_feedback(
    child_id: str = Query(..., min_length=1, max_length=64),
    window_days: int = Query(default=30, ge=1, le=365),
    parent: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> ParentFeedbackSummary:
    """Parent reads aggregated feedback for one of their own children.

    Verifies parent ownership of ``child_id`` BEFORE running the
    aggregation so a 403 hides the existence of unrelated children.
    """
    try:
        child_uuid = uuid.UUID(child_id)
        parent_uuid = uuid.UUID(parent.parent_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="child_not_found") from exc

    res = await db.execute(
        select(Child).where(
            and_(Child.id == child_uuid, Child.parent_id == parent_uuid)
        )
    )
    child = res.scalar_one_or_none()
    if child is None:
        raise HTTPException(status_code=404, detail="child_not_found")

    return await compute_parent_feedback_summary(
        db, parent.parent_id, child_uuid, window_days
    )
