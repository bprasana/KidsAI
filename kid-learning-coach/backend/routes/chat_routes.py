"""Kid chat routes — image upload + WebSocket frame loop + session extension.

Endpoints
---------
- ``POST /api/chat/upload-image`` — multipart upload guarded by a child JWT.
  Validates size + magic bytes, encrypts, persists.
- ``POST /api/chat/extend-session`` — kid-driven session extension. Bumps
  ``child_sessions.ends_at`` by 15/30/45 minutes (capped at
  :data:`config.session_policy.MAX_TOTAL_SESSION_MINUTES`) and re-issues
  a child JWT with the updated exp. NEVER triggers a new-device OTP.
- ``WS /api/chat/ws`` — bearer-subprotocol auth (``Sec-WebSocket-Protocol:
  bearer.<jwt>``), then dispatches frames between
  :mod:`services.orchestrator` and the kid client. Self-ticks every 30s
  to push the one-shot 5-minute time warning even when the kid is silent.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from math import ceil
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
    WebSocket,
)
from fastapi.websockets import WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession

from config.session_policy import (
    EXTENSION_INCREMENTS,
    MAX_EXTENSIONS_PER_SESSION,
    MAX_TOTAL_SESSION_MINUTES,
    is_in_warn_window,
    is_valid_increment,
)
from middleware.auth_middleware import require_child_jwt
from middleware.session_clock import validate_child_session_active
from models.auth_models import (
    ExtendSessionRequest,
    ExtendSessionResponse,
    ExtensionEntry,
)
from models.db_models import Child, ChildSession
from services import auth_service, orchestrator
from services.ephemeral_store import get_ephemeral_store
from services.image_store import store_image
from utils.config import get_settings
from utils.db import get_db
from utils.jwt_helpers import ChildClaims, JwtValidationError, decode_jwt, issue_child_jwt
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

router = APIRouter(prefix="/api/chat", tags=["chat"])

WS_BEARER_PREFIX = "bearer."
WS_CLOSE_INVALID_TOKEN = 4401
WS_CLOSE_TIME_UP = 4408
# How often the WS loop wakes up (independent of kid input) to check the
# 5-minute warning threshold + the time-up cutoff. 30s is a good balance:
# fast enough that the warning lands well within the
# WARN_5MIN_LOWER..UPPER window, slow enough that idle sessions don't burn
# CPU. The session janitor (60s) is the safety net for sessions whose WS
# has dropped.
WS_TICK_INTERVAL_S: float = 30.0


# ---------------------------------------------------------------------------
# Image upload


@router.post("/upload-image")
async def upload_image(
    file: UploadFile = File(...),
    caption: str | None = Form(None),
    claims: ChildClaims = Depends(require_child_jwt),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    await validate_child_session_active(claims, db)
    file_bytes = await file.read()
    child_key = await _resolve_child_key(claims, db)
    settings = get_settings()
    try:
        result = await store_image(
            uuid.UUID(claims.child_id),
            claims.child_session_id,
            child_key,
            file_bytes,
            file.content_type or "",
            settings.data_path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if caption:
        log.info(
            "upload_image_with_caption",
            extra={"child_session_id_hash": hash_id(claims.child_session_id)},
        )
    return result


# ---------------------------------------------------------------------------
# Extend session


@router.post("/extend-session", response_model=ExtendSessionResponse)
async def extend_session(
    body: ExtendSessionRequest,
    claims: ChildClaims = Depends(require_child_jwt),
    db: AsyncSession = Depends(get_db),
) -> ExtendSessionResponse:
    """Bump ``child_sessions.ends_at`` by 15/30/45 minutes.

    Validation:
        - ``minutes`` must be one of :data:`EXTENSION_INCREMENTS`.
        - The session row must still exist and not be ended.
        - The session must not already be expired (``ends_at > now``).
        - ``extended_count`` must be below
          :data:`MAX_EXTENSIONS_PER_SESSION`.
        - The new total duration (started_at..new_ends_at) must be
          ≤ :data:`MAX_TOTAL_SESSION_MINUTES`.

    On success: writes a fresh ``{at, minutes, requester}`` row into
    ``extension_history_json``, increments ``extended_count``, re-issues
    a child JWT bound to the SAME ``jti`` (so any open WS keeps working),
    and pushes a ``session_extended`` LiveFrame to the parent live mirror.

    NEVER triggers an OTP — the kid is already authenticated by the
    existing child JWT. The parent sees the event live via the dashboard.
    """
    minutes = body.minutes
    if not is_valid_increment(minutes):
        raise HTTPException(
            status_code=400,
            detail=(
                "minutes must be one of "
                f"{sorted(EXTENSION_INCREMENTS)}"
            ),
        )
    sess = await db.get(ChildSession, uuid.UUID(claims.child_session_id))
    if sess is None or sess.ended_at is not None or sess.end_reason is not None:
        raise HTTPException(status_code=410, detail="Session already ended.")
    now = _now()
    if sess.ends_at <= now:
        raise HTTPException(status_code=410, detail="Session already expired.")
    # Phase 9.2 BE gap B — per-child override of the global extensions cap.
    # ``Child.max_extensions_per_session`` is NULL for kids that should
    # inherit the global ceiling; a non-NULL value (0..6, validated at
    # the PATCH layer) replaces it for this kid only. The total-minutes
    # cap (MAX_TOTAL_SESSION_MINUTES) deliberately stays global.
    child_row = await db.get(Child, sess.child_id)
    per_session_cap = (
        child_row.max_extensions_per_session
        if child_row is not None and child_row.max_extensions_per_session is not None
        else MAX_EXTENSIONS_PER_SESSION
    )
    if (sess.extended_count or 0) >= per_session_cap:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Maximum {per_session_cap} extensions per session."
            ),
        )
    new_ends_at = sess.ends_at + timedelta(minutes=minutes)
    new_total_minutes = (new_ends_at - sess.started_at).total_seconds() / 60.0
    if new_total_minutes > MAX_TOTAL_SESSION_MINUTES:
        raise HTTPException(
            status_code=400,
            detail=(
                "Cannot exceed "
                f"{MAX_TOTAL_SESSION_MINUTES}-minute total session length."
            ),
        )
    sess.ends_at = new_ends_at
    sess.extended_count = (sess.extended_count or 0) + 1
    history: list[dict[str, Any]] = list(sess.extension_history_json or [])
    history.append(
        {
            "at": now.isoformat(),
            "minutes": minutes,
            "requester": "child",
        }
    )
    # SQLAlchemy needs a fresh list reference to see the change on a JSON
    # column type that doesn't track in-place mutation.
    sess.extension_history_json = history
    await db.commit()
    await db.refresh(sess)

    # Re-issue a child JWT with the same jti + the new exp window. We
    # ceil up to the next minute so the JWT exp is never earlier than
    # ``ends_at`` itself.
    new_ttl_minutes = max(int(ceil((new_ends_at - now).total_seconds() / 60.0)), 1)
    new_jwt, _ = issue_child_jwt(
        claims.child_id,
        claims.child_session_id,
        jti=claims.jti,
        ttl_minutes=new_ttl_minutes,
    )

    # Sync the in-memory orchestrator ctx so the WS self-tick + janitor see
    # the new ends_at + reset the 5-min warning gate (the new window opens
    # again at new_ends_at - 5min).
    ctx = orchestrator.get_session(claims.child_session_id)
    if ctx is not None:
        ctx.ends_at = new_ends_at
        ctx.warned_5min = False
        ctx.extended_count = sess.extended_count

    orchestrator.publish_session_extended(
        claims.child_session_id,
        minutes_added=minutes,
        ends_at=new_ends_at,
        extended_count=sess.extended_count,
    )

    # Phase 9.3 — also fan the ``session_extended`` frame back to the kid
    # WS so the kid client's one-shot ``time_warning`` dedupe gate
    # (``timeWarningSeenRef`` in ``useChat``) clears. Without this, a
    # second fast-forward into the warn window would never re-render the
    # TimeWarningPrompt because the dedupe ref stays ``true`` for the
    # remainder of the session, blocking the cap-reached UX path.
    if ctx is not None and ctx.kid_emit is not None:
        try:
            await ctx.kid_emit(
                {
                    "type": "session_extended",
                    "minutes_added": minutes,
                    "extended_count": sess.extended_count,
                    "ends_at": new_ends_at.isoformat(),
                }
            )
        except Exception as exc:  # pragma: no cover - defensive
            log.debug(
                "session_extended_kid_emit_failed",
                extra={"reason": repr(exc)[:80]},
            )

    # Lazy metrics emit — sibling agent owns the ``record_event`` impl;
    # the shim is a no-op until they land.
    try:
        from services.metrics_shim import record_event as _record_metric  # lazy
        _record_metric(
            event_type="session_extended",
            actor_type="child",
            child_id=claims.child_id,
            child_session_id=claims.child_session_id,
            value={
                "minutes_added": minutes,
                "extended_count": sess.extended_count,
                "new_total_minutes": int(new_total_minutes),
            },
        )
    except Exception as exc:  # pragma: no cover - defensive
        log.debug("session_extended_metric_skipped", extra={"reason": repr(exc)[:80]})

    log.info(
        "session_extended",
        extra={
            "child_session_id_hash": hash_id(claims.child_session_id),
            "minutes_added": minutes,
            "extended_count": sess.extended_count,
        },
    )
    return ExtendSessionResponse(
        ends_at=new_ends_at,
        extended_count=sess.extended_count,
        jwt=new_jwt,
        minutes_added=minutes,
        history=[ExtensionEntry(**h) for h in history],
    )


async def _resolve_child_key(claims: ChildClaims, db: AsyncSession) -> bytes:
    """Pull CK from the ephemeral store, or open the active grant on miss."""
    store = get_ephemeral_store()
    raw = store.get(claims.child_session_id, orchestrator.CK_STORE_KEY)
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    try:
        ck = await orchestrator._open_active_grant_ck(uuid.UUID(claims.child_id), db)
    except Exception as exc:
        log.warning("upload_open_grant_failed", extra={"reason": repr(exc)})
        raise HTTPException(status_code=503, detail="Session not ready.") from exc
    if ck is None:
        raise HTTPException(status_code=403, detail="Session not active.")
    store.put(claims.child_session_id, orchestrator.CK_STORE_KEY, ck)
    return ck


# ---------------------------------------------------------------------------
# WebSocket


@router.websocket("/ws")
async def ws_chat(
    websocket: WebSocket,
    db: AsyncSession = Depends(get_db),
) -> None:
    """Validate the bearer subprotocol JWT, then run the frame dispatch loop."""
    token, accepted_subprotocol = _extract_subprotocol_jwt(websocket)
    if token is None or accepted_subprotocol is None:
        await websocket.close(code=WS_CLOSE_INVALID_TOKEN)
        return
    try:
        claims_dict = decode_jwt(token, "child")
    except JwtValidationError:
        await websocket.close(code=WS_CLOSE_INVALID_TOKEN)
        return
    sess_row = await auth_service.get_child_session_by_jti(claims_dict["jti"], db)
    if sess_row is None or sess_row.ended_at is not None:
        await websocket.close(code=WS_CLOSE_INVALID_TOKEN)
        return
    if sess_row.ends_at <= _now():
        await websocket.close(code=WS_CLOSE_TIME_UP)
        return

    child_claims = ChildClaims(
        child_id=str(sess_row.child_id),
        child_session_id=str(sess_row.id),
        jti=claims_dict["jti"],
        expires_at=sess_row.ends_at,
    )
    await websocket.accept(subprotocol=accepted_subprotocol)
    ctx = await _ensure_session_context(child_claims, sess_row.ends_at, websocket, db)
    if ctx is None:
        return
    if not ctx.onboarding_done and ctx.onboarding_step == 0:
        await _emit_first_onboarding(websocket, ctx)

    async def emit(frame: dict[str, Any]) -> None:
        await _ws_emit(websocket, frame)

    # Hand the WS emit-callable to the orchestrator session ctx so the
    # session janitor (60s sweep) can push the one-shot 5-minute warning
    # even when the kid is silent. Cleared in finally so a stale WS never
    # gets called after disconnect.
    ctx.kid_emit = emit
    try:
        await _ws_loop(websocket, child_claims, emit, db)
    finally:
        # Transient WS disconnects (page reload, brief network blip, React
        # strict-mode double-mount in dev) MUST NOT end the orchestrator
        # session; the JWT and the session row stay valid until ends_at, and
        # the next WS reconnect re-attaches to the same in-memory context.
        # Real terminal endings flow through the time-up branch in _ws_loop or
        # through the parent kill switch.
        if ctx.kid_emit is emit:
            ctx.kid_emit = None
        try:
            await websocket.close()
        except Exception:
            pass


async def _ws_loop(
    websocket: WebSocket,
    claims: ChildClaims,
    emit: Any,
    db: AsyncSession,
) -> bool:
    """Run the receive-dispatch loop. Returns ``True`` if it ended the session.

    Two coroutines race each iteration: ``receive_text()`` (kid sent us
    something) and ``sleep(WS_TICK_INTERVAL_S)`` (idle tick). On every
    wake — whether triggered by input or the tick — we re-check the
    time-up cutoff and the 5-minute warning window so an idle kid still
    sees the warning + time-up frame at the right moment.
    """
    recv_task: asyncio.Task[str] | None = None
    while True:
        if recv_task is None or recv_task.done():
            recv_task = asyncio.create_task(websocket.receive_text())
        tick_task: asyncio.Task[None] = asyncio.create_task(
            asyncio.sleep(WS_TICK_INTERVAL_S)
        )
        try:
            done, _pending = await asyncio.wait(
                {recv_task, tick_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
        except asyncio.CancelledError:
            recv_task.cancel()
            tick_task.cancel()
            raise

        if tick_task in done:
            tick_task.result()  # consume; never raises (sleep doesn't throw)
        else:
            tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, BaseException):
                await tick_task

        if recv_task in done:
            try:
                raw = recv_task.result()
            except WebSocketDisconnect:
                return False
            recv_task = None  # consumed; next loop spawns a fresh one
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                await emit({"type": "error", "message": "Bad message format."})
            else:
                if not isinstance(data, dict):
                    await emit({"type": "error", "message": "Bad message format."})
                else:
                    await _dispatch_frame(claims, data, emit, db)

        # Whether we got input or just a tick, re-evaluate session timing.
        if await _check_time_warning_and_time_up(claims, emit, db):
            return True


async def _check_time_warning_and_time_up(
    claims: ChildClaims,
    emit: Any,
    db: AsyncSession,
) -> bool:
    """Run the 5-min-warning + time-up cutoff checks once.

    Returns ``True`` iff we ended the session (caller must exit the loop).
    Idempotent on the warning side — gated by ``ctx.warned_5min``.
    """
    ctx = orchestrator.get_session(claims.child_session_id)
    if ctx is None:
        return True
    seconds_remaining = int((ctx.ends_at - _now()).total_seconds())
    if seconds_remaining <= 0:
        await emit(
            {
                "type": "session_end",
                "reason": "time_up",
                "message": "Time's up! See you next time.",
            }
        )
        await orchestrator.on_session_end(claims.child_session_id, "time_up", db)
        return True
    if not ctx.warned_5min and is_in_warn_window(seconds_remaining):
        ctx.warned_5min = True
        minutes_remaining = max(int(round(seconds_remaining / 60.0)), 1)
        await emit(
            {
                "type": "time_warning",
                "minutes_remaining": minutes_remaining,
                "can_extend": True,
            }
        )
        log.info(
            "ws_5min_warning",
            extra={
                "child_session_id_hash": hash_id(claims.child_session_id),
                "minutes_remaining": minutes_remaining,
            },
        )
    return False


async def _dispatch_frame(
    claims: ChildClaims,
    data: dict[str, Any],
    emit: Any,
    db: AsyncSession,
) -> None:
    kind = data.get("type")
    try:
        if kind == "user_message":
            await orchestrator.on_user_message(
                claims.child_session_id, str(data.get("content", "")), emit, db
            )
        elif kind == "user_image":
            caption_value = data.get("caption")
            caption = caption_value if isinstance(caption_value, str) else None
            await orchestrator.on_user_image(
                claims.child_session_id,
                str(data.get("image_id", "")),
                caption,
                emit,
                db,
            )
        elif kind == "onboarding_answer":
            await orchestrator.on_onboarding_answer(
                claims.child_session_id,
                int(data.get("step", 0)),
                str(data.get("answer", "")),
                emit,
                db,
            )
        else:
            await emit({"type": "error", "message": "Unknown message type."})
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning(
            "ws_dispatch_error",
            extra={
                "reason": repr(exc),
                "child_session_id_hash": hash_id(claims.child_session_id),
            },
        )
        await emit({"type": "error", "message": "Something went wrong. Try again?"})


async def _ensure_session_context(
    claims: ChildClaims,
    ends_at: datetime,
    websocket: WebSocket,
    db: AsyncSession,
) -> orchestrator.SessionContext | None:
    ctx = orchestrator.get_session(claims.child_session_id)
    if ctx is not None:
        return ctx
    try:
        child_key = await orchestrator._open_active_grant_ck(
            uuid.UUID(claims.child_id), db
        )
    except Exception as exc:
        log.warning("ws_open_grant_fail", extra={"reason": repr(exc)})
        await _ws_emit(
            websocket,
            {"type": "error", "message": "Session couldn't load. Ask your parent."},
        )
        await websocket.close()
        return None
    if child_key is None:
        await _ws_emit(
            websocket,
            {
                "type": "session_end",
                "reason": "error",
                "message": "Ask your parent to enable your sessions.",
            },
        )
        await websocket.close()
        return None
    return await orchestrator.on_session_start(
        child_id=uuid.UUID(claims.child_id),
        child_session_id=claims.child_session_id,
        ends_at=ends_at,
        child_key=child_key,
        db=db,
    )


async def _emit_first_onboarding(
    websocket: WebSocket, ctx: orchestrator.SessionContext
) -> None:
    first = orchestrator.ONBOARDING_QUESTIONS[0]
    frame: dict[str, Any] = {
        "type": "onboarding_step",
        "step": int(first["step"]),
        "total": int(first["total"]),
        "question": str(first["question"]),
    }
    if "options" in first:
        frame["options"] = list(first["options"])
    ctx.onboarding_step = 1
    await _ws_emit(websocket, frame)


# ---------------------------------------------------------------------------
# Helpers


def _extract_subprotocol_jwt(
    websocket: WebSocket,
) -> tuple[str | None, str | None]:
    """Return ``(jwt, subprotocol)`` if a ``bearer.<jwt>`` subprotocol is offered."""
    raw = websocket.scope.get("subprotocols")
    if not isinstance(raw, list):
        return None, None
    for sp in raw:
        if isinstance(sp, str) and sp.startswith(WS_BEARER_PREFIX):
            jwt_value = sp[len(WS_BEARER_PREFIX):]
            if jwt_value:
                return jwt_value, sp
    return None, None


async def _ws_emit(websocket: WebSocket, frame: dict[str, Any]) -> None:
    try:
        await websocket.send_text(json.dumps(frame))
    except Exception as exc:
        log.warning("ws_emit_fail", extra={"reason": repr(exc)})


def _now() -> datetime:
    return datetime.now(UTC)
