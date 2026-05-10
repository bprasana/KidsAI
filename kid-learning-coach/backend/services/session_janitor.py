"""Periodic sweeper for expired child sessions + 5-minute warning push.

Two responsibilities, intentionally combined into one task because both
operate on the same in-DB list of ``child_sessions WHERE ended_at IS NULL``:

1. **Expire sweep** — for any row with ``ends_at <= now()``, call
   :func:`services.orchestrator.on_session_end` with
   ``reason="time_up"``. This is what makes the dashboard's
   ``/api/dashboard/live/sessions`` route DB-authoritative: even if no
   live WebSocket is attached (and therefore no ``_ws_loop`` tick is
   firing) the row gets cleaned up within ``DEFAULT_INTERVAL_S``.
2. **5-min warning push** — for any active row whose
   ``ends_at - now()`` falls in the warn window
   (:data:`config.session_policy.WARN_5MIN_*`) AND whose orchestrator
   :class:`SessionContext` hasn't yet emitted the warning, push a
   ``time_warning`` frame both to the kid's WS (via
   :data:`SessionContext.kid_emit`) and to the parent live mirror.

Lifecycle
---------
The janitor is started once from :func:`main.lifespan` and cancelled on
shutdown. It is a single asyncio task; multi-process deployments need a
distributed scheduler (Redis lock + multi-replica lease) — out of scope
for v1.

Failure handling
----------------
Every iteration is wrapped in a broad ``try/except`` so a transient DB
hiccup (or a bug in :func:`on_session_end`) cannot kill the loop. The
loop sleeps :data:`DEFAULT_INTERVAL_S` between iterations regardless.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from config.session_policy import (
    WARN_5MIN_LOWER_S,
    WARN_5MIN_UPPER_S,
    is_in_warn_window,
)
from models.db_models import ChildSession
from services.live_session_bus import LiveFrame, get_live_bus
from utils.db import SessionLocal
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

DEFAULT_INTERVAL_S: int = 60

_task: asyncio.Task[None] | None = None


def _now() -> datetime:
    return datetime.now(UTC)


async def start_janitor(interval_s: int = DEFAULT_INTERVAL_S) -> asyncio.Task[None]:
    """Spawn the singleton janitor task. Idempotent.

    Returns the running task so callers can ``await`` cancellation in
    tests; the production caller (FastAPI lifespan) just fires-and-forgets.
    """
    global _task
    if _task is not None and not _task.done():
        return _task
    _task = asyncio.create_task(_run_loop(interval_s), name="session-janitor")
    log.info("session_janitor_started", extra={"interval_s": interval_s})
    return _task


async def stop_janitor() -> None:
    """Cancel the janitor task. Idempotent."""
    global _task
    if _task is None:
        return
    _task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await _task
    _task = None
    log.info("session_janitor_stopped")


async def _run_loop(interval_s: int) -> None:
    """The forever-loop. Each tick runs one full sweep and sleeps."""
    while True:
        try:
            await sweep_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            log.warning("session_janitor_iteration_failed", extra={"reason": repr(exc)[:120]})
        try:
            await asyncio.sleep(interval_s)
        except asyncio.CancelledError:
            raise


async def sweep_once() -> dict[str, int]:
    """Run a single janitor pass against the DB. Returns counts for tests.

    The return shape ``{expired, warned, scanned}`` is stable; downstream
    metrics (sibling-owned) may scrape it.
    """
    counts = {"expired": 0, "warned": 0, "scanned": 0}
    async with SessionLocal() as db:
        rows = (
            await db.scalars(
                select(ChildSession).where(ChildSession.ended_at.is_(None))
            )
        ).all()
        counts["scanned"] = len(rows)
        now = _now()
        for sess in rows:
            sec_remaining = int((sess.ends_at - now).total_seconds())
            if sec_remaining <= 0:
                counts["expired"] += 1
                await _expire_session(str(sess.id), db)
                continue
            if is_in_warn_window(sec_remaining):
                if await _push_5min_warning(str(sess.id), sec_remaining):
                    counts["warned"] += 1
    return counts


async def _expire_session(child_session_id: str, _db: Any) -> None:
    """Run the orchestrator's session-end path for an expired row.

    We import lazily to avoid a circular import (orchestrator imports
    auth_service which is in the same package).
    """
    try:
        from services import orchestrator  # lazy
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("janitor_orchestrator_import_failed", extra={"reason": repr(exc)[:120]})
        return
    # ``on_session_end`` is no-op when there's no live SessionContext (the
    # kid was never connected). It still updates the DB row through
    # ``_update_db_session_end`` if we pass an active session, but for
    # un-warmed rows we update the DB directly here as a backstop.
    ctx = orchestrator.get_session(child_session_id)
    async with SessionLocal() as db2:
        if ctx is not None:
            try:
                await orchestrator.on_session_end(child_session_id, "time_up", db2)
            except Exception as exc:
                log.warning("janitor_on_session_end_failed", extra={"reason": repr(exc)[:120]})
        else:
            await _update_orphan_session_row(child_session_id, db2)
    log.info(
        "janitor_expired_session",
        extra={"child_session_id_hash": hash_id(child_session_id)},
    )


async def _update_orphan_session_row(child_session_id: str, db: Any) -> None:
    """Mark an un-warmed session row ended (no in-memory ctx to drive
    :func:`orchestrator.on_session_end`)."""
    import uuid as _uuid

    try:
        sess = await db.get(ChildSession, _uuid.UUID(child_session_id))
        if sess is None or sess.ended_at is not None:
            return
        sess.ended_at = _now()
        sess.end_reason = "time_up"
        await db.commit()
    except Exception as exc:
        log.warning("janitor_orphan_update_failed", extra={"reason": repr(exc)[:120]})


async def _push_5min_warning(
    child_session_id: str, seconds_remaining: int
) -> bool:
    """Emit a one-shot ``time_warning`` frame to the kid + parent mirror.

    Returns ``True`` iff the warning was pushed (i.e. it had not already
    fired for this session). Idempotency is enforced by
    :data:`SessionContext.warned_5min`; if there is no live ctx, we
    publish to the bus only (parent mirror gets it; the next WS mount
    can decide whether to surface to the kid).
    """
    try:
        from services import orchestrator  # lazy
    except Exception:  # pragma: no cover
        return False
    ctx = orchestrator.get_session(child_session_id)
    if ctx is None:
        # No live context -> push to parent mirror only; the kid will see
        # the warning when their WS reconnects (the WS loop also self-warns).
        _publish_warning_to_bus(child_session_id, seconds_remaining)
        return False
    if ctx.warned_5min:
        return False
    ctx.warned_5min = True
    minutes_remaining = max(int(round(seconds_remaining / 60.0)), 1)
    frame: dict[str, Any] = {
        "type": "time_warning",
        "minutes_remaining": minutes_remaining,
        "can_extend": True,
    }
    if ctx.kid_emit is not None:
        try:
            await ctx.kid_emit(frame)
        except Exception as exc:
            log.warning("janitor_kid_emit_failed", extra={"reason": repr(exc)[:120]})
    _publish_warning_to_bus(child_session_id, seconds_remaining)
    log.info(
        "janitor_5min_warning",
        extra={
            "child_session_id_hash": hash_id(child_session_id),
            "minutes_remaining": minutes_remaining,
        },
    )
    return True


def _publish_warning_to_bus(child_session_id: str, seconds_remaining: int) -> None:
    minutes_remaining = max(int(round(seconds_remaining / 60.0)), 1)
    get_live_bus().publish(
        child_session_id,
        LiveFrame(
            role="system",
            content="",
            timestamp=_now(),
            kind="time_warning",
            metadata={
                "minutes_remaining": minutes_remaining,
                "can_extend": True,
            },
        ),
    )


__all__ = [
    "DEFAULT_INTERVAL_S",
    "WARN_5MIN_LOWER_S",
    "WARN_5MIN_UPPER_S",
    "start_janitor",
    "stop_janitor",
    "sweep_once",
]
