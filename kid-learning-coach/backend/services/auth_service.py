"""Core auth service.

All public functions are async. They take an ``AsyncSession`` so the same code
runs against Postgres in production and against in-memory SQLite in tests.

Design notes:

- ``_now()`` is module-level so tests can monkeypatch it (no freezegun dep).
- Errors are raised as typed :class:`AuthError` subclasses; the route layer
  translates them to HTTP status codes.
- Logs only ever include hashed identifiers — never email, OTP, JWT, or key
  material. The PII redaction filter in :mod:`utils.logger` is a defence in
  depth, not the primary control.
- DA-4 (encryption) is imported lazily inside :func:`issue_grant` so this
  module imports cleanly even before DA-4 lands.
"""

from __future__ import annotations

import base64
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from middleware.device_fingerprint import compute_fingerprint_hash
from models.auth_models import (
    ChildSummary,
    FingerprintInput,
    KidStartSessionResponse,
    OtpPurpose,
    SignupRequest,
)
from models.db_models import (
    AuditLogEntry,
    Child,
    ChildSession,
    Device,
    KidAccessGrant,
    OtpChallenge,
    Parent,
    ParentSession,
)
from services.email_service import EmailProvider
from utils.config import get_settings
from utils.jwt_helpers import issue_child_jwt, issue_parent_jwt
from utils.logger import get_logger, hash_id
from utils.otp import constant_time_equals, generate_otp, hash_otp

log = get_logger(__name__)

OTP_TTL_MINUTES = 5
LOCKOUT_FAILED_THRESHOLD = 8
LOCKOUT_WINDOW_MINUTES = 15

# Phase 9.1 hot-fix — defence-in-depth window for new-device OTP dedupe.
#
# The primary dedupe key in :func:`_request_new_device_otp` is the
# ``pending_device_id`` stored in ``OtpChallenge.context_json``. That key
# is correct only as long as the kid tab keeps hashing to the SAME
# ``devices`` row. The 9.1 cookie regression proved that a stale assumption
# (e.g. frontend forgetting ``credentials: 'include'``, a missed cookie on
# a fresh browser, a fingerprint helper bug) is enough to mint a new
# ``devices`` row on every poll, which makes the pending_device_id key
# differ on every call, which sends one ``new_device`` OTP per poll —
# the parent's inbox got flooded once every ~7 seconds.
#
# To make a future regression non-fatal we add a SECOND dedupe gate: even
# if the pending_device_id differs, we will not mint another ``new_device``
# OTP for the SAME ``(parent, child)`` within this short window. The
# kid-side polling cadence is 5s and the parent's typical click-the-OTP
# flow is on the order of seconds, so 60s is short enough to never block
# a legitimate "different child link, same parent" flow but long enough
# to absorb a noisy poll storm.
NEW_DEVICE_OTP_RESEND_WINDOW_SECONDS = 60

# Per-purpose 1-hour rate limits. The legacy single-bucket
# ``OTP_RATE_LIMIT_PER_HOUR`` was a footgun (Phase 8 lesson): a burst of
# kid-tab ``new_device`` polls would exhaust the parent's bucket and lock
# legitimate ``login`` OTPs out for an hour. We now bucket per
# ``(parent_id, purpose)`` so ``new_device`` spam never starves ``login``.
#
# ``new_device`` is bumped to 10/hr because the dedupe in
# :func:`_request_new_device_otp` already collapses repeated kid-tab polls
# onto a single OTP row, and the remaining 10/hr ceiling protects against
# truly novel-device storms (e.g. a parent forwarding the kid URL to a
# friend's phone). ``login`` and ``passphrase_reset`` stay at 5/hr because
# both are real human-typed flows; 5 is plenty.
OTP_RATE_LIMITS: dict[str, int] = {
    "login": 5,
    "new_device": 10,
    "passphrase_reset": 5,
}

# Default fallback for any purpose not explicitly listed (defence in depth).
OTP_RATE_LIMIT_DEFAULT = 5

# Backwards-compat alias kept for any external code that imported the
# legacy single-bucket constant. New code should consult ``OTP_RATE_LIMITS``.
OTP_RATE_LIMIT_PER_HOUR = OTP_RATE_LIMITS["login"]

ChildSessionCallback = Callable[[uuid.UUID, uuid.UUID, datetime], None]


def _now() -> datetime:
    """UTC now. Tests monkeypatch this attribute on the module to control time."""
    return datetime.now(UTC)


# ---------------------------------------------------------------------------
# Typed errors


class AuthError(Exception):
    """Base class for auth-domain failures with a route-layer status hint."""

    status_code: int = 400
    detail: str = "auth_error"

    def __init__(self, detail: str | None = None) -> None:
        super().__init__(detail or self.detail)
        if detail:
            self.detail = detail


class AuthRateLimited(AuthError):
    status_code = 429
    detail = "Too many requests. Please try again later."


class AuthLockedOut(AuthError):
    status_code = 423
    detail = "Account temporarily locked. Please try again in 15 minutes."


class AuthInvalidOtp(AuthError):
    status_code = 401
    detail = "That code didn't match. Please try again."


class AuthNotFound(AuthError):
    status_code = 404
    detail = "Not found."


class AuthGrantInactive(AuthError):
    status_code = 423
    detail = "Ask your parent to enable your sessions."


class AuthOutsideHours(AuthError):
    status_code = 423
    detail = "Sessions aren't open right now. Try again during your active hours."


class AuthForbidden(AuthError):
    status_code = 403
    detail = "Forbidden."


# ---------------------------------------------------------------------------
# Helpers


def _email_hash(email: str) -> str:
    import hashlib
    return hashlib.sha256(email.lower().strip().encode("utf-8")).hexdigest()


def _new_jti() -> str:
    return secrets.token_hex(16)


def _new_link_nonce() -> str:
    return secrets.token_hex(32)


async def _audit(
    db: AsyncSession,
    *,
    actor_type: str,
    actor_hash: str | None,
    event: str,
    metadata: dict[str, Any] | None = None,
) -> None:
    db.add(
        AuditLogEntry(
            actor_type=actor_type,
            actor_hash=actor_hash,
            event=event,
            metadata_json=metadata,
        )
    )
    # Phase 9.1: mirror the audit row into the metric_events ledger so
    # the admin metrics aggregator has a single, structured source of
    # truth for OTP / login / kill-switch / etc. events. Best-effort —
    # NEVER block the auth path on this.
    try:
        # Lazy import keeps auth_service decoupled from metrics_service
        # at module-load time and avoids a circular import.
        from models.db_models import MetricEvent  # noqa: PLC0415

        meta = metadata or {}
        parent_h = (
            actor_hash if actor_type in ("parent", "system") else None
        ) or meta.get("parent_id_hash")
        child_h = (
            actor_hash if actor_type == "child" else None
        ) or meta.get("child_id_hash")
        cs_h = meta.get("child_session_id_hash")
        db.add(
            MetricEvent(
                event_type=event,
                actor_type=actor_type,
                parent_id_hash=parent_h,
                child_id_hash=child_h,
                child_session_id_hash=cs_h,
                value_json=meta or None,
            )
        )
    except Exception as exc:  # noqa: BLE001 - audit must never break the request
        log.warning(
            "metric_event_mirror_failed",
            extra={"event": event, "reason": repr(exc)[:120]},
        )


# ---------------------------------------------------------------------------
# Session-start hook (DA-5 hooks in here)


_session_callbacks: list[ChildSessionCallback] = []


def register_child_session_callback(fn: ChildSessionCallback) -> None:
    """Register a sync callback fired after a child session is created."""
    _session_callbacks.append(fn)


def _fire_session_callbacks(
    child_session_id: uuid.UUID, child_id: uuid.UUID, ends_at: datetime
) -> None:
    for fn in list(_session_callbacks):
        try:
            fn(child_session_id, child_id, ends_at)
        except Exception as exc:
            log.warning(
                "child_session_callback_error",
                extra={"reason": repr(exc)},
            )


# ---------------------------------------------------------------------------
# Signup / OTP / login


async def signup(req: SignupRequest, db: AsyncSession) -> Parent:
    """Persist a new parent row using the wrapped MK material from the browser."""
    h = _email_hash(req.email)
    existing = await db.scalar(select(Parent).where(Parent.email_hash == h))
    if existing is not None:
        return existing
    # Footgun 1 (closed): persist the email under the server KEK at signup
    # so the new-device OTP / report-ready alert paths can deliver mail
    # after a backend restart, even before the parent's first login.
    # Lazy import keeps signup decoupled from alert_service at module load.
    from services.alert_service import encrypt_email_for_storage  # noqa: PLC0415

    encrypted_email = encrypt_email_for_storage(req.email)
    parent = Parent(
        email_hash=h,
        kdf_salt=req.salt,
        kdf_iterations=req.kdf_iterations,
        wrapped_master_key=req.wrapped_master_key,
        wrapped_master_key_nonce=req.wrapped_master_key_nonce,
        alerts_email_encrypted=encrypted_email,
    )
    db.add(parent)
    await db.flush()
    await _audit(
        db,
        actor_type="parent",
        actor_hash=hash_id(str(parent.id)),
        event="parent_signup",
    )
    await db.commit()
    log.info("parent_signup", extra={"parent_id_hash": hash_id(str(parent.id))})
    return parent


async def _get_parent_by_email(db: AsyncSession, email: str) -> Parent | None:
    return cast(
        Parent | None,
        await db.scalar(
            select(Parent).where(Parent.email_hash == _email_hash(email))
        ),
    )


async def request_otp(
    email: str,
    purpose: OtpPurpose,
    context: dict[str, Any] | None,
    db: AsyncSession,
    email_provider: EmailProvider,
) -> int:
    """Generate + send an OTP. Returns TTL in seconds. Raises ``AuthRateLimited``."""
    parent = await _get_parent_by_email(db, email)
    if parent is None:
        raise AuthNotFound("No account found for that email.")
    now = _now()
    window_start = now - timedelta(hours=1)
    # Per-purpose bucketing: a flood of ``new_device`` OTPs from a kid tab
    # MUST NOT block a real parent ``login`` flow. We count rows for this
    # purpose only; each bucket has its own ceiling in OTP_RATE_LIMITS.
    count = await db.scalar(
        select(func.count())
        .select_from(OtpChallenge)
        .where(
            and_(
                OtpChallenge.parent_id == parent.id,
                OtpChallenge.purpose == purpose,
                OtpChallenge.created_at >= window_start,
            )
        )
    )
    bucket_limit = OTP_RATE_LIMITS.get(purpose, OTP_RATE_LIMIT_DEFAULT)
    # Phase 9.3 test switch: in ENV=test the E2E suite mints many fresh
    # parents and many fresh kid devices in a tight loop, which would
    # otherwise trip this hourly cap and start returning 429 in the
    # middle of a spec. We do NOT relax the ``login`` bucket so the
    # ``parent-onboarding`` spec still proves the production rate-limit
    # response surface — only ``new_device`` and ``passphrase_reset``
    # get bumped.
    if get_settings().is_test and purpose in {"new_device", "passphrase_reset"}:
        bucket_limit = max(bucket_limit, 1000)
    if (count or 0) >= bucket_limit:
        await _audit(
            db,
            actor_type="parent",
            actor_hash=hash_id(str(parent.id)),
            event="otp_rate_limited",
            metadata={"purpose": purpose, "bucket_limit": bucket_limit},
        )
        await db.commit()
        raise AuthRateLimited()

    code = generate_otp()
    challenge = OtpChallenge(
        parent_id=parent.id,
        purpose=purpose,
        code_hash=hash_otp(code),
        expires_at=now + timedelta(minutes=OTP_TTL_MINUTES),
        context_json=context,
    )
    db.add(challenge)
    await _audit(
        db,
        actor_type="parent",
        actor_hash=hash_id(str(parent.id)),
        event="otp_sent",
        metadata={"purpose": purpose},
    )
    await db.commit()
    await email_provider.send_otp(
        to_email=email, code=code, purpose=purpose, ttl_minutes=OTP_TTL_MINUTES
    )
    return OTP_TTL_MINUTES * 60


async def _count_recent_failed_attempts(
    db: AsyncSession, parent_id: uuid.UUID
) -> int:
    cutoff = _now() - timedelta(minutes=LOCKOUT_WINDOW_MINUTES)
    total = await db.scalar(
        select(func.coalesce(func.sum(OtpChallenge.attempts), 0)).where(
            and_(
                OtpChallenge.parent_id == parent_id,
                OtpChallenge.created_at >= cutoff,
            )
        )
    )
    return int(total or 0)


async def verify_otp(
    email: str, code: str, purpose: str, db: AsyncSession
) -> Parent:
    """Verify an OTP. Raises on lockout, expiry, or mismatch."""
    parent = await _get_parent_by_email(db, email)
    if parent is None:
        raise AuthInvalidOtp()
    fails = await _count_recent_failed_attempts(db, parent.id)
    if fails >= LOCKOUT_FAILED_THRESHOLD:
        raise AuthLockedOut()
    now = _now()
    challenge = await db.scalar(
        select(OtpChallenge)
        .where(
            and_(
                OtpChallenge.parent_id == parent.id,
                OtpChallenge.purpose == purpose,
                OtpChallenge.consumed_at.is_(None),
                OtpChallenge.expires_at >= now,
            )
        )
        .order_by(OtpChallenge.created_at.desc())
        .limit(1)
    )
    if challenge is None:
        raise AuthInvalidOtp()
    if not constant_time_equals(challenge.code_hash, hash_otp(code)):
        challenge.attempts = (challenge.attempts or 0) + 1
        await _audit(
            db,
            actor_type="parent",
            actor_hash=hash_id(str(parent.id)),
            event="otp_verify_fail",
            metadata={"purpose": purpose},
        )
        await db.commit()
        raise AuthInvalidOtp()
    challenge.consumed_at = now
    parent.last_login_at = now
    await _audit(
        db,
        actor_type="parent",
        actor_hash=hash_id(str(parent.id)),
        event="otp_verify_success",
        metadata={"purpose": purpose},
    )
    # New-device approval side effect: flip the pending Device row to approved
    # so the kid's idempotent ``start_child_session`` poll succeeds on its
    # next tick. Without this the kid loop would never exit ``needs_otp``.
    if purpose == "new_device":
        ctx = challenge.context_json or {}
        pending_device_id = ctx.get("pending_device_id")
        if pending_device_id:
            try:
                dev_uuid = uuid.UUID(str(pending_device_id))
            except ValueError:
                dev_uuid = None
            if dev_uuid is not None:
                device = await db.get(Device, dev_uuid)
                if device is not None and device.approved_at is None:
                    device.approved_at = now
                    await _audit(
                        db,
                        actor_type="parent",
                        actor_hash=hash_id(str(parent.id)),
                        event="device_approved",
                        metadata={
                            "device_id_hash": hash_id(str(device.id)),
                            "child_id_hash": hash_id(str(device.child_id)),
                        },
                    )
    # Footgun 1 (closed): refresh the persistent ``alerts_email_encrypted``
    # column BEFORE we commit. Idempotent overwrite — a parent who rotates
    # their email lands on the new value the moment they next log in.
    # Failure here MUST NOT block login; we log + drop the update so the
    # parent still gets a session even if the KEK is mid-rotation.
    try:
        from services.alert_service import encrypt_email_for_storage  # noqa: PLC0415

        encrypted = encrypt_email_for_storage(email)
        if encrypted is not None:
            parent.alerts_email_encrypted = encrypted
    except Exception as exc:  # pragma: no cover - defensive
        log.warning(
            "parent_email_persist_failed",
            extra={
                "parent_id_hash": hash_id(str(parent.id)),
                "reason": repr(exc)[:120],
            },
        )
    await db.commit()
    # Hot-cache the plaintext in-process for the rest of this process'
    # lifetime. The persistent column above is the durable backstop; the
    # cache is the fast path on subsequent OTP/alert dispatches.
    try:
        from services.alert_service import remember_parent_email  # lazy
        remember_parent_email(str(parent.id), email)
    except Exception as exc:  # pragma: no cover - never block login on cache write
        log.warning(
            "parent_email_cache_failed",
            extra={"parent_id_hash": hash_id(str(parent.id)), "reason": repr(exc)[:120]},
        )
    return parent


# ---------------------------------------------------------------------------
# Parent sessions


async def issue_parent_session(
    parent: Parent, db: AsyncSession
) -> tuple[ParentSession, str]:
    """Insert a parent_sessions row + return the JWT bound to it."""
    settings = get_settings()
    jti = _new_jti()
    token, expires_at = issue_parent_jwt(
        str(parent.id), jti=jti, ttl_hours=settings.jwt_ttl_hours
    )
    sess = ParentSession(
        parent_id=parent.id,
        jwt_jti=jti,
        expires_at=expires_at,
    )
    db.add(sess)
    await _audit(
        db,
        actor_type="parent",
        actor_hash=hash_id(str(parent.id)),
        event="parent_session_issued",
    )
    await db.commit()
    return sess, token


async def revoke_parent_session(jti: str, db: AsyncSession) -> None:
    """Mark a parent_sessions row revoked. Idempotent."""
    sess = await db.scalar(select(ParentSession).where(ParentSession.jwt_jti == jti))
    if sess is None or sess.revoked_at is not None:
        return
    sess.revoked_at = _now()
    await _audit(
        db,
        actor_type="parent",
        actor_hash=hash_id(str(sess.parent_id)),
        event="parent_session_revoked",
    )
    await db.commit()


async def get_parent_session_by_jti(
    jti: str, db: AsyncSession
) -> ParentSession | None:
    return cast(
        ParentSession | None,
        await db.scalar(
            select(ParentSession).where(ParentSession.jwt_jti == jti)
        ),
    )


async def get_child_session_by_jti(
    jti: str, db: AsyncSession
) -> ChildSession | None:
    return cast(
        ChildSession | None,
        await db.scalar(
            select(ChildSession).where(ChildSession.jwt_jti == jti)
        ),
    )


# ---------------------------------------------------------------------------
# Children listing for VerifyOtpResponse


async def list_children_summary(
    parent_id: uuid.UUID, db: AsyncSession
) -> list[ChildSummary]:
    rows = (
        await db.scalars(
            select(Child)
            .where(Child.parent_id == parent_id)
            .order_by(Child.created_at.asc())
        )
    ).all()
    summaries: list[ChildSummary] = []
    now = _now()
    for child in rows:
        grant = await db.scalar(
            select(KidAccessGrant)
            .where(
                and_(
                    KidAccessGrant.child_id == child.id,
                    KidAccessGrant.revoked_at.is_(None),
                    KidAccessGrant.expires_at > now,
                )
            )
            .order_by(KidAccessGrant.expires_at.desc())
            .limit(1)
        )
        summaries.append(
            ChildSummary(
                id=str(child.id),
                nickname_hint=child.nickname_hint,
                link_url=f"/kid/{child.link_token_nonce}",
                session_minutes=child.session_minutes,
                active_hours_start=child.active_hours_start,
                active_hours_end=child.active_hours_end,
                has_active_grant=grant is not None,
                grant_expires_at=grant.expires_at if grant else None,
                wrapped_child_key_mk=child.wrapped_child_key_mk,
                wrapped_child_key_mk_nonce=child.wrapped_child_key_mk_nonce,
                max_extensions_per_session=child.max_extensions_per_session,
                allow_kid_extension_without_otp=child.allow_kid_extension_without_otp,
            )
        )
    return summaries


# ---------------------------------------------------------------------------
# Grants (DA-4 boundary)


async def issue_grant(
    parent_id: uuid.UUID,
    child_id: uuid.UUID,
    plaintext_child_key: bytes,
    days: int | None,
    parent_session: ParentSession | None,
    db: AsyncSession,
) -> KidAccessGrant:
    """Wrap the child key under the server KEK and persist the grant.

    The plaintext key is held in memory only for the duration of this call.
    """
    child = await db.scalar(
        select(Child).where(and_(Child.id == child_id, Child.parent_id == parent_id))
    )
    if child is None:
        raise AuthNotFound("Child not found.")
    settings = get_settings()
    days_eff = days or settings.default_grant_days
    from services.key_manager import issue_grant as km_issue_grant  # lazy

    ct, nonce, kek_version = km_issue_grant(plaintext_child_key)
    grant = KidAccessGrant(
        child_id=child.id,
        issued_by_parent_session_id=parent_session.id if parent_session else None,
        wrapped_child_key_kek=ct,
        wrapped_child_key_kek_nonce=nonce,
        kek_version=kek_version,
        expires_at=_now() + timedelta(days=days_eff),
    )
    db.add(grant)
    await _audit(
        db,
        actor_type="parent",
        actor_hash=hash_id(str(parent_id)),
        event="grant_issued",
        metadata={
            "child_id_hash": hash_id(str(child.id)),
            "days": days_eff,
        },
    )
    await db.commit()
    return grant


async def revoke_grant(
    parent_id: uuid.UUID, grant_id: uuid.UUID, db: AsyncSession
) -> None:
    grant = await _load_grant_for_parent(db, parent_id, grant_id)
    if grant is None:
        raise AuthNotFound("Grant not found.")
    if grant.revoked_at is not None:
        return
    grant.revoked_at = _now()
    await _audit(
        db,
        actor_type="parent",
        actor_hash=hash_id(str(parent_id)),
        event="grant_revoked",
        metadata={"child_id_hash": hash_id(str(grant.child_id))},
    )
    await db.commit()


async def _load_grant_for_parent(
    db: AsyncSession, parent_id: uuid.UUID, grant_id: uuid.UUID
) -> KidAccessGrant | None:
    return cast(
        KidAccessGrant | None,
        await db.scalar(
            select(KidAccessGrant)
            .join(Child, Child.id == KidAccessGrant.child_id)
            .where(and_(KidAccessGrant.id == grant_id, Child.parent_id == parent_id))
        ),
    )


async def list_grants(
    parent_id: uuid.UUID, db: AsyncSession
) -> list[KidAccessGrant]:
    rows = (
        await db.scalars(
            select(KidAccessGrant)
            .join(Child, Child.id == KidAccessGrant.child_id)
            .where(Child.parent_id == parent_id)
            .order_by(KidAccessGrant.issued_at.desc())
        )
    ).all()
    return list(rows)


# ---------------------------------------------------------------------------
# Child session lifecycle


@dataclass(frozen=True)
class _ChildLookup:
    child: Child


async def _lookup_active_child(db: AsyncSession, link_nonce: str) -> Child:
    child = await db.scalar(
        select(Child).where(Child.link_token_nonce == link_nonce)
    )
    if child is None or child.link_revoked:
        raise AuthNotFound("This link isn't active. Please ask your parent for a new one.")
    return child


async def _has_active_grant(db: AsyncSession, child_id: uuid.UUID) -> bool:
    grant = await db.scalar(
        select(KidAccessGrant)
        .where(
            and_(
                KidAccessGrant.child_id == child_id,
                KidAccessGrant.revoked_at.is_(None),
                KidAccessGrant.expires_at > _now(),
            )
        )
        .limit(1)
    )
    return grant is not None


async def _find_or_create_pending_device(
    db: AsyncSession, child_id: uuid.UUID, fp_hash: str
) -> Device:
    device = await db.scalar(
        select(Device).where(
            and_(Device.child_id == child_id, Device.fingerprint_hash == fp_hash)
        )
    )
    if device is None:
        device = Device(child_id=child_id, fingerprint_hash=fp_hash)
        db.add(device)
        await db.flush()
    return device


def _within_active_hours(child: Child, now: datetime) -> bool:
    hour = now.hour
    start, end = child.active_hours_start, child.active_hours_end
    if start <= end:
        return start <= hour < end
    return hour >= start or hour < end


async def start_child_session(
    link_nonce: str,
    fingerprint: FingerprintInput,
    db: AsyncSession,
    email_provider: EmailProvider,
    *,
    stable_device_id: str | None = None,
) -> KidStartSessionResponse:
    """Implements the kid-link-to-session flow described in the playbook.

    ``stable_device_id`` (optional) is folded into the fingerprint hash so
    a same-browser revisit collapses onto the same Device row even when
    Chrome bumps its UA or the screen mode changes between visits. The
    route layer reads this from a long-lived HttpOnly ``klc_device``
    cookie and seeds it on first contact (see
    :mod:`routes.auth_routes.child_session`).
    """
    child = await _lookup_active_child(db, link_nonce)
    if not await _has_active_grant(db, child.id):
        raise AuthGrantInactive()
    fp_hash = compute_fingerprint_hash(
        fingerprint.user_agent,
        fingerprint.screen,
        fingerprint.tz,
        fingerprint.lang,
        stable_id=stable_device_id,
    )
    device = await _find_or_create_pending_device(db, child.id, fp_hash)
    if device.approved_at is None:
        await _request_new_device_otp(db, child, device, email_provider)
        return KidStartSessionResponse(
            requires_otp=True,
            message=(
                "Your parent needs to approve this device — they'll see a code in their email."
            ),
        )
    if not _within_active_hours(child, _now()):
        raise AuthOutsideHours()
    # Approved-device fast path: this is the OTP-skip the user reported was
    # broken before Phase 9.1. Audit + metric so we can prove in production
    # that approved devices are NOT minting extra OTP rows.
    await _audit(
        db,
        actor_type="child",
        actor_hash=hash_id(str(child.id)),
        event="device_reused",
        metadata={
            "device_id_hash": hash_id(str(device.id)),
            "child_id_hash": hash_id(str(child.id)),
        },
    )
    try:
        from services.metrics_shim import record_event as _record_metric  # lazy
        _record_metric(
            event_type="device_reused",
            actor_type="child",
            child_id=str(child.id),
            value={"device_id_hash": hash_id(str(device.id))},
        )
    except Exception as exc:  # pragma: no cover - never block session start
        log.debug("device_reused_metric_skipped", extra={"reason": repr(exc)[:80]})
    return await _create_child_session(db, child, device)


async def _request_new_device_otp(
    db: AsyncSession, child: Child, device: Device, email_provider: EmailProvider
) -> None:
    parent = await db.get(Parent, child.parent_id)
    if parent is None:
        raise AuthNotFound("Parent missing.")

    now = _now()
    rows = (
        await db.execute(
            select(OtpChallenge)
            .where(
                and_(
                    OtpChallenge.parent_id == parent.id,
                    OtpChallenge.purpose == "new_device",
                    OtpChallenge.consumed_at.is_(None),
                    OtpChallenge.expires_at > now,
                )
            )
            .order_by(OtpChallenge.created_at.desc())
            .limit(8)
        )
    ).scalars().all()
    existing = next(
        (
            r
            for r in rows
            if isinstance(r.context_json, dict)
            and r.context_json.get("pending_device_id") == str(device.id)
        ),
        None,
    )
    if existing is not None:
        log.info(
            "new_device_otp_reused",
            extra={
                "parent_id_hash": hash_id(str(parent.id)),
                "child_id_hash": hash_id(str(child.id)),
                "device_id_hash": hash_id(str(device.id)),
                "ttl_seconds_left": int(
                    (existing.expires_at - now).total_seconds()
                ),
            },
        )
        return
    # Phase 9.1 hot-fix — defence-in-depth window dedupe.
    #
    # If we got here the pending_device_id key did NOT match an existing
    # row, which means either (a) this is the genuine first new-device
    # request, or (b) the kid tab is rapidly minting fresh ``devices``
    # rows (cookie regression, fingerprint drift bug, ...). Distinguish
    # the two by scanning the same recent batch of unconsumed
    # ``new_device`` challenges for one with the SAME ``child_id_hash``
    # created within the resend window. If any matches, drop this
    # request silently — log the suppression so we have a metric trail.
    child_h = hash_id(str(child.id))
    window_start = now - timedelta(seconds=NEW_DEVICE_OTP_RESEND_WINDOW_SECONDS)
    recent = next(
        (
            r
            for r in rows
            if isinstance(r.context_json, dict)
            and r.context_json.get("child_id_hash") == child_h
            and r.created_at >= window_start
        ),
        None,
    )
    if recent is not None:
        log.info(
            "new_device_otp_window_dedupe",
            extra={
                "parent_id_hash": hash_id(str(parent.id)),
                "child_id_hash": child_h,
                "device_id_hash": hash_id(str(device.id)),
                "matched_challenge_id_hash": hash_id(str(recent.id)),
                "window_seconds": NEW_DEVICE_OTP_RESEND_WINDOW_SECONDS,
            },
        )
        return
    code = generate_otp()
    challenge = OtpChallenge(
        parent_id=parent.id,
        purpose="new_device",
        code_hash=hash_otp(code),
        expires_at=now + timedelta(minutes=OTP_TTL_MINUTES),
        context_json={
            "pending_device_id": str(device.id),
            "child_id_hash": hash_id(str(child.id)),
        },
    )
    db.add(challenge)
    await _audit(
        db,
        actor_type="system",
        actor_hash=hash_id(str(parent.id)),
        event="otp_sent",
        metadata={"purpose": "new_device", "child_id_hash": hash_id(str(child.id))},
    )
    await db.commit()

    # Footgun 1 (closed): use the durable helper that falls back to the
    # ``parents.alerts_email_encrypted`` column on a cache miss. This is
    # the path that survives backend restarts — without it, every
    # ``--force-recreate`` reset ``delivered`` to ``false`` until the
    # parent logged in again.
    from services.alert_service import get_parent_email  # lazy

    to_email = await get_parent_email(parent.id, db)
    if to_email is not None:
        try:
            await email_provider.send_otp(
                to_email=to_email,
                code=code,
                purpose="new_device",
                ttl_minutes=OTP_TTL_MINUTES,
            )
        except Exception as exc:
            log.warning(
                "new_device_otp_send_failed",
                extra={
                    "parent_id_hash": hash_id(str(parent.id)),
                    "reason": repr(exc)[:120],
                },
            )

    placeholder = base64.urlsafe_b64encode(parent.email_hash.encode()).decode()
    log.info(
        "new_device_otp_dispatch",
        extra={
            "parent_id_hash": hash_id(str(parent.id)),
            "child_id_hash": hash_id(str(child.id)),
            "device_id_hash": hash_id(str(device.id)),
            "delivery_target_ref": placeholder[:8],
            "delivered": to_email is not None,
        },
    )


async def _create_child_session(
    db: AsyncSession, child: Child, device: Device
) -> KidStartSessionResponse:
    settings = get_settings()
    jti = _new_jti()
    cs_id = uuid.uuid4()
    ttl = child.session_minutes
    token, expires_at = issue_child_jwt(
        str(child.id), str(cs_id), jti=jti, ttl_minutes=ttl
    )
    sess = ChildSession(
        id=cs_id,
        child_id=child.id,
        device_id=device.id,
        jwt_jti=jti,
        ends_at=expires_at,
    )
    db.add(sess)
    await _audit(
        db,
        actor_type="child",
        actor_hash=hash_id(str(child.id)),
        event="session_start",
        metadata={
            "child_session_id_hash": hash_id(str(cs_id)),
            "device_id_hash": hash_id(str(device.id)),
        },
    )
    await db.commit()
    _fire_session_callbacks(cs_id, child.id, expires_at)
    log.info(
        "child_session_started",
        extra={
            "child_id_hash": hash_id(str(child.id)),
            "child_session_id_hash": hash_id(str(cs_id)),
        },
    )
    _ = settings  # reserved for ws_url base if/when separated
    return KidStartSessionResponse(
        child_session_id=str(cs_id),
        jwt=token,
        ws_url=f"/api/chat/ws?token={token}",
        ends_at=expires_at,
        requires_otp=False,
    )


async def kill_child_session(
    parent_id: uuid.UUID, child_session_id: uuid.UUID, db: AsyncSession
) -> None:
    """Parent kill switch. Looks up child_sessions row, scopes via parent_id.

    Also pushes a ``session_end`` frame to the kid's live WS (if any) so
    the kid surface flips to ``SessionEnded`` immediately rather than
    waiting on the 60s session-janitor / chat-tick path. The kid's
    ``useChat`` hook treats ``session_end`` with ``reason="parent_kill"``
    exactly like ``time_up`` — the chat shell unmounts and ``SessionEnded``
    renders with ``data-end-reason="parent_kill"``.
    """
    sess = await db.scalar(
        select(ChildSession)
        .join(Child, Child.id == ChildSession.child_id)
        .where(
            and_(
                ChildSession.id == child_session_id,
                Child.parent_id == parent_id,
            )
        )
    )
    if sess is None:
        raise AuthNotFound("Session not found.")
    if sess.ended_at is not None:
        return
    now = _now()
    sess.ended_at = now
    sess.end_reason = "parent_kill"
    await _audit(
        db,
        actor_type="parent",
        actor_hash=hash_id(str(parent_id)),
        event="kill_switch",
        metadata={"child_session_id_hash": hash_id(str(child_session_id))},
    )
    await db.commit()
    # Best-effort live notification: lazy import to avoid the
    # auth_service ↔ orchestrator import cycle. Failures here MUST NOT
    # mask the successful DB kill — the parent has done their job, the
    # kid will eventually catch up via the next janitor sweep.
    try:
        from services import orchestrator  # lazy
        ctx = orchestrator.get_session(str(child_session_id))
        if ctx is not None and ctx.kid_emit is not None:
            try:
                await ctx.kid_emit(
                    {
                        "type": "session_end",
                        "reason": "parent_kill",
                        "message": "Your parent ended this session.",
                    }
                )
            except Exception as exc:  # pragma: no cover - never block on emit
                log.warning(
                    "kill_kid_emit_failed",
                    extra={
                        "child_session_id_hash": hash_id(str(child_session_id)),
                        "reason": repr(exc)[:120],
                    },
                )
            # Run the orchestrator's end-of-session bookkeeping so the
            # in-memory ctx is purged and any compile/cleanup hooks fire
            # the same way they would on a time_up.
            try:
                await orchestrator.on_session_end(
                    str(child_session_id), "parent_kill", db
                )
            except Exception as exc:  # pragma: no cover - defensive
                log.warning(
                    "kill_on_session_end_failed",
                    extra={
                        "child_session_id_hash": hash_id(str(child_session_id)),
                        "reason": repr(exc)[:120],
                    },
                )
    except Exception as exc:  # pragma: no cover - defensive
        log.warning(
            "kill_orchestrator_import_failed",
            extra={"reason": repr(exc)[:120]},
        )


async def session_status(jwt_jti: str, db: AsyncSession) -> dict[str, Any]:
    """Return a small status dict for either a parent or child JWT."""
    p = await get_parent_session_by_jti(jwt_jti, db)
    if p is not None:
        active = p.revoked_at is None and p.expires_at > _now()
        return {
            "active": active,
            "role": "parent",
            "expires_at": p.expires_at,
            "subject_id": hash_id(str(p.parent_id)),
        }
    c = await get_child_session_by_jti(jwt_jti, db)
    if c is not None:
        active = (
            c.ended_at is None and c.ends_at > _now()
        )
        return {
            "active": active,
            "role": "child",
            "expires_at": c.ends_at,
            "subject_id": hash_id(str(c.child_id)),
        }
    raise AuthNotFound("Session not found.")


# ---------------------------------------------------------------------------
# Test/dev helpers


async def expire_otp_challenges_for_test(
    parent_id: uuid.UUID, db: AsyncSession
) -> None:
    """Force-expire all unconsumed OTPs for a parent — used by tests only."""
    past = _now() - timedelta(minutes=OTP_TTL_MINUTES + 1)
    await db.execute(
        update(OtpChallenge)
        .where(
            and_(
                OtpChallenge.parent_id == parent_id,
                OtpChallenge.consumed_at.is_(None),
            )
        )
        .values(expires_at=past)
    )
    await db.commit()
