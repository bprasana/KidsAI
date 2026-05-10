"""Parent-dashboard HTTP + WebSocket endpoints.

Routes mounted under /api/parent and /api/dashboard. All require parent JWT
except where noted.

Endpoints:
- POST   /api/parent/children            create a child + return signed link URL
- GET    /api/parent/children            list children for the parent
- GET    /api/parent/children/{id}       child detail (incl. wrapped CK for client decryption)
- PATCH  /api/parent/children/{id}       update settings (time limit, active hours, nickname hint)
- DELETE /api/parent/children/{id}       hard delete (cascade to data)
- GET    /api/dashboard/sessions/{child_id}   list recent sessions
- GET    /api/dashboard/report/{child_id}     latest encrypted weekly report
- GET    /api/dashboard/live/sessions         active child sessions for this parent
- WS     /api/dashboard/live/{child_session_id}   live-mirror parent stream
"""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from middleware.auth_middleware import require_parent_jwt
from models.dashboard_models import (
    AlertsResponse,
    ChildDetailResponse,
    CreateChildRequest,
    EncryptedReportResponse,
    LiveSessionInfo,
    PendingDeviceAlert,
    ReportSummary,
    UpdateChildRequest,
)
from models.db_models import AuditLogEntry, Child, ChildSession, KidAccessGrant, Parent
from services.alerts_service import compute_pending_alerts
from services.live_session_bus import get_live_bus
from services.wiki_store import WikiStore
from utils.config import get_settings
from utils.db import get_db
from utils.jwt_helpers import JwtValidationError, ParentClaims, decode_jwt
from utils.logger import get_logger, hash_id

log = get_logger(__name__)
settings = get_settings()

parent_router = APIRouter(prefix="/api/parent", tags=["parent"])
dashboard_router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


def _now() -> datetime:
    return datetime.now(UTC)


def _build_link_url(link_nonce: str) -> str:
    base = settings.cors_origins[0] if settings.cors_origins else "http://localhost:5173"
    return f"{base.rstrip('/')}/kid/{link_nonce}"


async def _load_child_or_404(child_id: str, parent_id: str, db: AsyncSession) -> Child:
    try:
        cid = uuid.UUID(child_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="child_not_found") from exc
    res = await db.execute(select(Child).where(Child.id == cid))
    child = res.scalar_one_or_none()
    if child is None or str(child.parent_id) != parent_id:
        raise HTTPException(status_code=404, detail="child_not_found")
    return child


async def _has_active_grant(child_id: uuid.UUID, db: AsyncSession) -> tuple[bool, datetime | None]:
    res = await db.execute(
        select(KidAccessGrant)
        .where(KidAccessGrant.child_id == child_id)
        .where(KidAccessGrant.revoked_at.is_(None))
        .order_by(KidAccessGrant.expires_at.desc())
        .limit(1)
    )
    grant = res.scalar_one_or_none()
    if grant is None:
        return False, None
    if grant.expires_at <= _now():
        return False, None
    return True, grant.expires_at


def _child_to_response(
    child: Child,
    *,
    link_url: str,
    has_grant: bool,
    grant_expires_at: datetime | None,
) -> ChildDetailResponse:
    """Project a ``Child`` ORM row into the wire response.

    Centralised so every endpoint that returns a child (create / list /
    get / patch) carries the same set of fields, including the Phase 9.2
    extension-policy pair. Callers compute ``link_url`` + grant state
    separately because the URL builder is host-aware and the grant scan
    is async.
    """
    return ChildDetailResponse(
        id=str(child.id),
        nickname_hint=child.nickname_hint,
        link_url=link_url,
        session_minutes=child.session_minutes,
        active_hours_start=child.active_hours_start,
        active_hours_end=child.active_hours_end,
        has_active_grant=has_grant,
        grant_expires_at=grant_expires_at,
        wrapped_child_key_mk=child.wrapped_child_key_mk,
        wrapped_child_key_mk_nonce=child.wrapped_child_key_mk_nonce,
        created_at=child.created_at,
        max_extensions_per_session=child.max_extensions_per_session,
        allow_kid_extension_without_otp=child.allow_kid_extension_without_otp,
    )


# ---------------------------------------------------------------------------
# Children CRUD


@parent_router.post(
    "/children",
    response_model=ChildDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_child(
    body: CreateChildRequest,
    parent: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> ChildDetailResponse:
    """Create a child record + return the signed kid URL."""
    link_nonce = secrets.token_hex(32)
    child = Child(
        id=uuid.uuid4(),
        parent_id=uuid.UUID(parent.parent_id),
        nickname_hint=body.nickname_hint,
        wrapped_child_key_mk=body.wrapped_child_key_mk,
        wrapped_child_key_mk_nonce=body.wrapped_child_key_mk_nonce,
        link_token_nonce=link_nonce,
        link_revoked=False,
        session_minutes=body.session_minutes,
        active_hours_start=body.active_hours_start,
        active_hours_end=body.active_hours_end,
        created_at=_now(),
    )
    db.add(child)
    await db.commit()
    await db.refresh(child)
    log.info("child_created", extra={"parent_hash": parent.parent_id_hash, "child_hash": hash_id(str(child.id))})
    has_grant, expires = await _has_active_grant(child.id, db)
    return _child_to_response(
        child,
        link_url=_build_link_url(link_nonce),
        has_grant=has_grant,
        grant_expires_at=expires,
    )


@parent_router.get("/children", response_model=list[ChildDetailResponse])
async def list_children(
    parent: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> list[ChildDetailResponse]:
    res = await db.execute(
        select(Child).where(Child.parent_id == uuid.UUID(parent.parent_id))
    )
    out: list[ChildDetailResponse] = []
    for child in res.scalars().all():
        has_grant, expires = await _has_active_grant(child.id, db)
        out.append(
            _child_to_response(
                child,
                link_url=_build_link_url(child.link_token_nonce),
                has_grant=has_grant,
                grant_expires_at=expires,
            )
        )
    return out


@parent_router.get("/children/{child_id}", response_model=ChildDetailResponse)
async def get_child(
    child_id: str,
    parent: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> ChildDetailResponse:
    child = await _load_child_or_404(child_id, parent.parent_id, db)
    has_grant, expires = await _has_active_grant(child.id, db)
    return _child_to_response(
        child,
        link_url=_build_link_url(child.link_token_nonce),
        has_grant=has_grant,
        grant_expires_at=expires,
    )


@parent_router.patch("/children/{child_id}", response_model=ChildDetailResponse)
async def update_child(
    child_id: str,
    body: UpdateChildRequest,
    parent: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> ChildDetailResponse:
    child = await _load_child_or_404(child_id, parent.parent_id, db)
    if body.nickname_hint is not None:
        child.nickname_hint = body.nickname_hint
    if body.session_minutes is not None:
        if body.session_minutes < 5 or body.session_minutes > 120:
            raise HTTPException(status_code=400, detail="session_minutes_out_of_range")
        child.session_minutes = body.session_minutes
    if body.active_hours_start is not None:
        if not 0 <= body.active_hours_start <= 23:
            raise HTTPException(status_code=400, detail="active_hours_invalid")
        child.active_hours_start = body.active_hours_start
    if body.active_hours_end is not None:
        if not 0 <= body.active_hours_end <= 23:
            raise HTTPException(status_code=400, detail="active_hours_invalid")
        child.active_hours_end = body.active_hours_end
    # Phase 9.2 BE gap B — extension policy. Numeric range (0..6) is
    # already enforced by the Pydantic ``Field(ge=0, le=6)`` constraint on
    # ``UpdateChildRequest``; if a future caller bypasses Pydantic we still
    # defend in depth here.
    extension_policy_changed = False
    if body.max_extensions_per_session is not None:
        if not 0 <= body.max_extensions_per_session <= 6:
            raise HTTPException(
                status_code=400, detail="max_extensions_per_session_out_of_range"
            )
        child.max_extensions_per_session = body.max_extensions_per_session
        extension_policy_changed = True
    if body.allow_kid_extension_without_otp is not None:
        child.allow_kid_extension_without_otp = body.allow_kid_extension_without_otp
        extension_policy_changed = True
    if extension_policy_changed:
        # Audit row carries both fields' final values so the trail is
        # self-contained even if only one was sent in this PATCH. We log
        # the parent who initiated and the hashed child id; never the raw
        # parent UUID (the actor_hash convention applied across the codebase).
        db.add(
            AuditLogEntry(
                actor_type="parent",
                actor_hash=parent.parent_id_hash,
                event="child_settings_updated",
                metadata_json={
                    "child_id_hash": hash_id(str(child.id)),
                    "max_extensions_per_session": child.max_extensions_per_session,
                    "allow_kid_extension_without_otp": child.allow_kid_extension_without_otp,
                },
            )
        )
    await db.commit()
    await db.refresh(child)
    log.info("child_updated", extra={"parent_hash": parent.parent_id_hash, "child_hash": hash_id(str(child.id))})
    has_grant, expires = await _has_active_grant(child.id, db)
    return _child_to_response(
        child,
        link_url=_build_link_url(child.link_token_nonce),
        has_grant=has_grant,
        grant_expires_at=expires,
    )


@parent_router.delete("/children/{child_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_child(
    child_id: str,
    parent: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> None:
    child = await _load_child_or_404(child_id, parent.parent_id, db)
    await db.delete(child)
    await db.commit()
    log.info("child_deleted", extra={"parent_hash": parent.parent_id_hash, "child_hash": hash_id(str(child.id))})
    return None


# ---------------------------------------------------------------------------
# Sessions + reports


@dashboard_router.get("/sessions/{child_id}", response_model=list[ReportSummary])
async def list_sessions(
    child_id: str,
    parent: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> list[ReportSummary]:
    child = await _load_child_or_404(child_id, parent.parent_id, db)
    wiki_store = WikiStore(Path(settings.data_dir))
    res = await db.execute(
        select(ChildSession)
        .where(ChildSession.child_id == child.id)
        .order_by(ChildSession.started_at.desc())
        .limit(50)
    )
    out: list[ReportSummary] = []
    for s in res.scalars().all():
        ended = s.ended_at or s.ends_at
        duration = max(int((ended - s.started_at).total_seconds() // 60), 0)
        out.append(
            ReportSummary(
                child_session_id=str(s.id),
                started_at=s.started_at,
                ended_at=s.ended_at,
                end_reason=s.end_reason,
                duration_minutes=duration,
                has_compiled_report=wiki_store.is_compiled(child.id, str(s.id)),
            )
        )
    return out


@dashboard_router.get("/report/{child_id}", response_model=EncryptedReportResponse)
async def get_latest_report(
    child_id: str,
    parent: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> EncryptedReportResponse:
    """Returns the latest encrypted wiki snapshot for the child.

    The snapshot is the bytes of the on-disk *.enc files concatenated as a
    JSON document. Decryption happens entirely client-side using CK (which
    the parent unwraps from MK in the browser).

    For MVP we return a single encrypted bundle of the index.md page. Future
    work: produce a structured report manifest.
    """
    child = await _load_child_or_404(child_id, parent.parent_id, db)
    wiki_store = WikiStore(Path(settings.data_dir))
    if not wiki_store.page_exists(child.id, "index.md"):
        raise HTTPException(status_code=404, detail="no_report_yet")
    raw_path = wiki_store.page_path(child.id, "index.md")
    blob = raw_path.read_bytes()
    if len(blob) < 12:
        raise HTTPException(status_code=500, detail="corrupt_report")
    nonce = blob[:12]
    ciphertext = blob[12:]
    # Find last modified time
    mtime = datetime.fromtimestamp(raw_path.stat().st_mtime, tz=UTC)
    return EncryptedReportResponse(
        child_id=str(child.id),
        last_updated_at=mtime,
        ciphertext=ciphertext,
        nonce=nonce,
    )


# ---------------------------------------------------------------------------
# Pending-approval alerts


@dashboard_router.get("/alerts", response_model=AlertsResponse)
async def list_pending_alerts(
    parent: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> AlertsResponse:
    """Return pending new-device approvals for this parent.

    Polled by the dashboard's ``<AlertsPanel>`` every ~10s. Read-only:
    the parent approves a pending device via ``POST /api/auth/verify-otp``;
    nothing here mutates the OTP / device tables. See
    :mod:`services.alerts_service` for the filtering + masking rules.
    """
    parent_obj = await db.get(Parent, uuid.UUID(parent.parent_id))
    if parent_obj is None:
        # JWT was valid + the parent_session row exists, but the Parent row
        # itself is gone (mid-cascade-delete?). Treat as "no alerts" rather
        # than 500ing the dashboard poll.
        return AlertsResponse(alerts=[])
    children = (
        await db.execute(
            select(Child).where(Child.parent_id == parent_obj.id)
        )
    ).scalars().all()
    alerts_raw = await compute_pending_alerts(db, parent_obj, children)
    response = AlertsResponse(
        alerts=[PendingDeviceAlert(**alert) for alert in alerts_raw]
    )
    if response.alerts:
        # Best-effort metric — never block the response on this. The shim
        # opens its own session + commits, swallows everything on failure.
        try:
            from services.metrics_shim import record_event  # lazy
            record_event(
                event_type="alerts_listed",
                actor_type="parent",
                parent_id=parent.parent_id,
                value={"count": len(response.alerts)},
            )
        except Exception as exc:  # noqa: BLE001 - metrics never block the route
            log.debug(
                "alerts_metric_skipped",
                extra={"reason": repr(exc)[:120]},
            )
    return response


# ---------------------------------------------------------------------------
# Live mirror


@dashboard_router.get("/live/sessions", response_model=list[LiveSessionInfo])
async def list_live_sessions(
    parent: ParentClaims = Depends(require_parent_jwt),
    db: AsyncSession = Depends(get_db),
) -> list[LiveSessionInfo]:
    """List sessions that are currently truly active for THIS parent.

    The DB is authoritative: a row is "active" iff ``ended_at IS NULL`` AND
    ``ends_at > now()``. We deliberately do NOT consult
    :class:`LiveSessionBus` for this filter (it's an in-process pub/sub
    that has no idea a session expired in the background); the bus is only
    consulted to surface ``has_open_ws`` so the dashboard can distinguish
    "logged in but disconnected" from "actively chatting".

    The session janitor (see ``services.session_janitor``) sweeps any
    rows whose ``ends_at`` has passed and flips them to ``ended_at`` /
    ``end_reason="time_up"`` within ~60s, so this list never lags by
    more than the sweeper interval.
    """
    now = _now()
    res = await db.execute(
        select(ChildSession, Child)
        .join(Child, Child.id == ChildSession.child_id)
        .where(Child.parent_id == uuid.UUID(parent.parent_id))
        .where(ChildSession.ended_at.is_(None))
        .where(ChildSession.ends_at > now)
        .order_by(ChildSession.started_at.desc())
        .limit(20)
    )
    bus = get_live_bus()
    open_ws_set = set(bus.list_active())
    out: list[LiveSessionInfo] = []
    for sess, child in res.all():
        out.append(
            LiveSessionInfo(
                child_session_id=str(sess.id),
                child_id=str(child.id),
                started_at=sess.started_at,
                ends_at=sess.ends_at,
                is_active=True,  # filter above guarantees this
                has_open_ws=str(sess.id) in open_ws_set,
                extended_count=sess.extended_count,
            )
        )
    return out


@dashboard_router.websocket("/live/{child_session_id}")
async def parent_live_mirror(
    websocket: WebSocket,
    child_session_id: str,
    db: AsyncSession = Depends(get_db),
) -> None:
    """Read-only mirror of the child's chat. Authenticates via the
    `Sec-WebSocket-Protocol: bearer.<jwt>` subprotocol like the kid WS does.

    Phase 9 follow-up — the DB lookup goes through the ``get_db`` dependency
    (same as every other route in this module) so integration tests can
    swap the engine via ``app.dependency_overrides``. Opening a private
    ``SessionLocal()`` would bypass the override and dial the production
    Postgres instance from inside the test process.
    """
    subprotocols = websocket.headers.get("sec-websocket-protocol", "").split(",")
    bearer_proto = next((p.strip() for p in subprotocols if p.strip().startswith("bearer.")), None)
    if bearer_proto is None:
        await websocket.close(code=4401)
        return
    token = bearer_proto.removeprefix("bearer.").strip()
    try:
        claims = decode_jwt(token, "parent")
    except JwtValidationError:
        await websocket.close(code=4401)
        return
    await websocket.accept(subprotocol=bearer_proto)
    try:
        # Authorize: ensure this child_session belongs to a child of this parent.
        try:
            sess_uuid = uuid.UUID(child_session_id)
        except ValueError:
            await websocket.close(code=4404)
            return

        res = await db.execute(
            select(ChildSession, Child)
            .join(Child, Child.id == ChildSession.child_id)
            .where(ChildSession.id == sess_uuid)
        )
        row = res.first()
        if row is None:
            await websocket.close(code=4404)
            return
        sess, child = row
        if str(child.parent_id) != str(claims.get("sub_uuid", "")) and str(child.parent_id) != claims.get("parent_id", ""):
            # JWT contains hashed parent id; do safer check by querying the DB:
            from models.db_models import ParentSession
            ps_res = await db.execute(
                select(ParentSession).where(ParentSession.jwt_jti == claims["jti"])
            )
            ps = ps_res.scalar_one_or_none()
            if ps is None or str(ps.parent_id) != str(child.parent_id):
                await websocket.close(code=4403)
                return
        bus = get_live_bus()
        async for frame in bus.subscribe(child_session_id):
            # The "__ended__" sentinel is the bus's way of signaling
            # session-end; convert it to the documented session_end frame.
            if frame.role == "system" and frame.content == "__ended__":
                await websocket.send_json({"type": "session_end"})
                break
            # All other frames go out in the documented wire shape:
            #   {type: user_turn|assistant_turn|token|time_warning|
            #         session_extended, text, timestamp, turn_id}
            # See LiveFrame.to_wire_dict() for the contract.
            await websocket.send_json(frame.to_wire_dict())
    except WebSocketDisconnect:
        return
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("parent_live_ws_error", extra={"reason": repr(exc)})
        try:
            await websocket.close(code=1011)
        except Exception:
            pass
