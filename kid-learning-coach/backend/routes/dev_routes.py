"""Dev-only routes. Only mounted when ``settings.is_test``.

Used by integration / E2E tests to:

* Fetch the most recent OTP captured by :class:`LocalCaptureProvider`
  (avoids reading real Gmail in CI).
* Fast-forward a child session's ``ends_at`` so timer-based UI states
  (warn, danger, ended) can be exercised without sleeping for real time.
* Append a parent_id to the in-memory ``ADMIN_PARENT_IDS`` allow-list
  so the Phase 9.3 admin-metrics journey can promote the just-created
  test parent to admin without restarting the backend container
  (Phase 9.3 addition).

These endpoints **MUST NOT** ship outside the test environment. The
``settings.is_test`` guard plus the conditional mount in :mod:`main`
provide defence in depth.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.ext.asyncio import AsyncSession

from models.db_models import ChildSession
from services.email_service import get_email_provider
from utils.config import get_settings
from utils.db import get_db

router = APIRouter(prefix="/dev", tags=["dev"], include_in_schema=False)


class LastOtpResponse(BaseModel):
    code: str
    purpose: str
    # Phase 9.3 — milliseconds since the epoch (UTC). The Playwright
    # ``latestOtpFor`` helper uses this to discriminate "newly minted"
    # captures from stale ones left behind by a previous spec when a
    # worker reuses one parent across multiple journeys.
    captured_at_ms: int


@router.get("/last-otp", response_model=LastOtpResponse)
async def last_otp(email: EmailStr = Query(...)) -> LastOtpResponse:
    """Return the most recent captured OTP for ``email``.

    404 when no OTP has been captured for that address yet — callers should
    poll for a few seconds before giving up.
    """
    settings = get_settings()
    if not settings.is_test:
        raise HTTPException(status_code=404, detail="Not found.")
    provider = get_email_provider()
    captured = provider.get_last_capture(str(email))
    if captured is None:
        raise HTTPException(status_code=404, detail="No captured OTP.")
    return LastOtpResponse(
        code=captured.code,
        purpose=captured.purpose,
        captured_at_ms=int(captured.captured_at.timestamp() * 1000),
    )


class FastForwardRequest(BaseModel):
    """Body for ``POST /dev/fast-forward``.

    Adjusts a live child session's ``ends_at`` so the kid UI's session-timer
    transitions (safe → warn → danger → ended) can be exercised in seconds
    instead of waiting for the real session minutes to elapse.
    """

    child_session_id: str
    seconds_until_end: int = Field(
        ...,
        description=(
            "How many seconds from now the session should end. Negative "
            "values move ``ends_at`` into the past (forces ended state)."
        ),
    )


class FastForwardResponse(BaseModel):
    child_session_id: str
    ends_at: datetime


@router.post("/fast-forward", response_model=FastForwardResponse)
async def fast_forward(
    body: FastForwardRequest,
    db: AsyncSession = Depends(get_db),
) -> FastForwardResponse:
    """Move ``ChildSession.ends_at`` to ``now + seconds_until_end``.

    Phase 9.3 — also reach into the in-process orchestrator session
    context to keep its mirrored ``ends_at`` in sync. The WS time-warning
    + time-up checks key off the ctx copy, NOT the DB row, so without
    this the kid would never see the prompt.
    """
    settings = get_settings()
    if not settings.is_test:
        raise HTTPException(status_code=404, detail="Not found.")
    try:
        cs_uuid = uuid.UUID(body.child_session_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail="child_session_id_invalid"
        ) from exc
    sess = await db.get(ChildSession, cs_uuid)
    if sess is None:
        raise HTTPException(status_code=404, detail="child_session_not_found")
    new_ends = datetime.now(UTC) + timedelta(seconds=body.seconds_until_end)
    sess.ends_at = new_ends
    await db.commit()
    # Mirror the new ``ends_at`` onto the live orchestrator ctx so the
    # WS-side ``_check_time_warning_and_time_up`` re-evaluates the
    # warning window on its next tick. We also clear ``warned_5min`` so
    # a re-fast-forwarded session can fire a NEW warning frame (the
    # extension flow re-uses the same csid, so the cap-reached test
    # depends on this reset).
    from config.session_policy import is_in_warn_window
    from services.orchestrator import get_session

    ctx = get_session(str(sess.id))
    if ctx is not None:
        ctx.ends_at = new_ends
        ctx.warned_5min = False
        # Phase 9.3 — synchronously push the ``time_warning`` frame from
        # here when the new ``ends_at`` already sits in the warn window.
        # The WS tick is 30s, which is on the edge of the Playwright
        # default per-action timeout; firing the frame inline shaves
        # 0–30s off the kid-extensions spec.
        sec_remaining = body.seconds_until_end
        if (
            sec_remaining > 0
            and is_in_warn_window(sec_remaining)
            and ctx.kid_emit is not None
        ):
            ctx.warned_5min = True
            minutes_remaining = max(int(round(sec_remaining / 60.0)), 1)
            try:
                await ctx.kid_emit(
                    {
                        "type": "time_warning",
                        "minutes_remaining": minutes_remaining,
                        "can_extend": True,
                    }
                )
            except Exception:  # pragma: no cover — defensive in test path
                # Don't fail the dev route on a transient WS hiccup; the
                # janitor / WS tick will retry on the next sweep.
                ctx.warned_5min = False
    return FastForwardResponse(
        child_session_id=str(sess.id), ends_at=new_ends
    )


class SeedAdminRequest(BaseModel):
    """Body for ``POST /dev/seed-admin``."""

    parent_id: str = Field(
        ...,
        description=(
            "Parent UUID to add to the in-memory ``settings.admin_parent_ids`` "
            "allow-list so the parent can call ``/api/admin/*`` without "
            "restarting the backend container."
        ),
    )


class SeedAdminResponse(BaseModel):
    parent_id: str
    admin_parent_ids: list[str]


@router.post("/seed-admin", response_model=SeedAdminResponse)
async def seed_admin(body: SeedAdminRequest) -> SeedAdminResponse:
    """Append ``parent_id`` to ``settings.admin_parent_ids`` (test only).

    The Phase 9.3 admin-metrics E2E spec mints a fresh parent via the
    capture-OTP signup path; once we know the dynamically-generated
    parent UUID we POST here so the next ``/api/admin/metrics`` probe
    succeeds. Idempotent — repeated calls are no-ops.

    Implementation note: the settings object is the cached
    :class:`Settings` singleton from ``utils.config.get_settings`` so
    mutating the list here is visible to every subsequent request in
    the same backend process.
    """
    settings = get_settings()
    if not settings.is_test:
        raise HTTPException(status_code=404, detail="Not found.")
    try:
        # Validate that the parent_id parses as a UUID; we don't store it
        # back as a UUID object since Settings.admin_parent_ids is list[str].
        uuid.UUID(body.parent_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail="parent_id_invalid"
        ) from exc
    if body.parent_id not in settings.admin_parent_ids:
        settings.admin_parent_ids.append(body.parent_id)
    return SeedAdminResponse(
        parent_id=body.parent_id,
        admin_parent_ids=list(settings.admin_parent_ids),
    )
