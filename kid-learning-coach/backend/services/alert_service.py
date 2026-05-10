"""Generic 'your weekly report is ready' alert path (DA-8).

Why this exists
---------------
The lint job runs server-side with KEK access; it never sees the parent's
plaintext email by default (the parents table only stores ``email_hash``).
We need the plaintext to deliver an alert email. Two layers cooperate:

1. **Process-local cache** (``_LATEST_PARENT_EMAILS``) — populated at
   :func:`services.auth_service.verify_otp`. Hot path for the lifetime
   of one Python process.
2. **Persistent column** (``parents.alerts_email_encrypted``) — stores
   the email as ``nonce(12) || ciphertext_with_tag`` under the server
   KEK. Survives restarts; populated at signup AND on every successful
   ``verify_otp(purpose="login")`` (idempotent — handles email
   rotation cleanly).

Footgun 1 (closed): :func:`get_parent_email` checks the cache first,
falls back to the encrypted column, warms the cache on hit, and only
returns ``None`` when both layers come up empty (a brand-new parent
who hasn't completed signup). The pre-existing
:func:`get_parent_email_if_known` helper is kept as a thin
backwards-compat wrapper around the cache only.

PII rules
---------
- Cache lives ONLY in process memory; never written to disk or logs.
- The encrypted column is opaque to logs and to wire responses.
- All log fields use ``hash_id(parent_id)`` — never the address itself.
- Email subject/body are hard-coded; they contain NO child nickname,
  NO transcript, NO wiki content, only a CTA URL with the ``child_id``.
"""

from __future__ import annotations

import uuid
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.db_models import Parent
from services.email_service import EmailProvider, LocalCaptureProvider
from utils.config import get_settings
from utils.crypto import EnvelopeDecryptError, decrypt_with_server_kek
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

__all__ = [
    "ALERT_PURPOSE",
    "ALERT_SUBJECT",
    "CapturedAlert",
    "build_cta_url",
    "encrypt_email_for_storage",
    "get_alert_captures",
    "get_parent_email",
    "get_parent_email_if_known",
    "remember_parent_email",
    "reset_alert_state",
    "send_report_ready_alert",
]

ALERT_SUBJECT = "Your weekly Kid Learning Coach report is ready"
ALERT_PURPOSE = "report_ready"

_LATEST_PARENT_EMAILS: dict[str, str] = {}
_ALERT_CAPTURES: deque[CapturedAlert]


@dataclass(frozen=True)
class CapturedAlert:
    """A single captured alert (test seam — populated whenever an alert is sent)."""

    to_email: str
    subject: str
    body: str
    parent_id: str
    child_id: str
    captured_at: datetime


_ALERT_CAPTURES = deque(maxlen=128)


# ---------------------------------------------------------------------------
# Email-cache helpers


def remember_parent_email(parent_id: str, email: str) -> None:
    """Cache the parent's plaintext email in-process.

    Called from :func:`services.auth_service.verify_otp` after a successful
    login. Idempotent — overwriting the cache for the same ``parent_id`` is
    fine. Logs only ``hash_id(parent_id)``; never the address itself.
    """
    if not parent_id or not email:
        return
    normalized = email.strip().lower()
    if not normalized:
        return
    _LATEST_PARENT_EMAILS[parent_id] = normalized
    log.info(
        "parent_email_cached",
        extra={"parent_id_hash": hash_id(parent_id), "had_email": True},
    )


def get_parent_email_if_known(parent_id: str) -> str | None:
    """Return the cached plaintext email for ``parent_id`` if present.

    Cache-only fast path. Prefer :func:`get_parent_email` for any new
    code path that already has access to an :class:`AsyncSession` — it
    falls back to the persistent ``parents.alerts_email_encrypted``
    column on a cache miss, which is the durable fix to Footgun 1.
    """
    return _LATEST_PARENT_EMAILS.get(parent_id)


async def get_parent_email(
    parent_id_or_session: str | uuid.UUID,
    db: AsyncSession,
) -> str | None:
    """Return the parent's plaintext email, surviving backend restarts.

    Lookup order:

    1. Process-local cache (fast path — populated at successful
       ``verify_otp(purpose="login")``).
    2. ``parents.alerts_email_encrypted`` column, decrypted under the
       server KEK and warmed back into the cache on success.
    3. ``None`` only if BOTH layers are empty — i.e. a brand-new parent
       who has not yet completed signup, or a row that pre-dates the
       Phase-9 follow-up migration AND who has not logged in since the
       deploy. The next successful login overwrites the column.

    A decrypt failure (tampered blob / wrong KEK / KEK rotation drift)
    is logged and treated as "unknown" — we never raise from this path
    so a single corrupt row cannot break the new-device OTP flow for
    every parent.

    The function accepts the parent's UUID either as a ``str`` or a
    ``uuid.UUID`` to make wiring through the auth service ergonomic.
    """
    pid_str = str(parent_id_or_session)
    cached = _LATEST_PARENT_EMAILS.get(pid_str)
    if cached is not None:
        return cached
    try:
        pid_uuid = uuid.UUID(pid_str)
    except ValueError:
        # A non-UUID identifier means the caller passed in something we
        # can't query against. Treat as unknown.
        return None
    blob = await db.scalar(
        select(Parent.alerts_email_encrypted).where(Parent.id == pid_uuid)
    )
    if blob is None:
        return None
    try:
        plaintext_bytes = decrypt_with_server_kek(bytes(blob))
    except EnvelopeDecryptError:
        log.warning(
            "parent_email_decrypt_failed",
            extra={"parent_id_hash": hash_id(pid_str)},
        )
        return None
    try:
        email = plaintext_bytes.decode("utf-8")
    except UnicodeDecodeError:
        log.warning(
            "parent_email_decode_failed",
            extra={"parent_id_hash": hash_id(pid_str)},
        )
        return None
    normalized = email.strip().lower()
    if not normalized:
        return None
    # Warm the cache so subsequent lookups within the same process avoid
    # the DB + crypto round-trip.
    _LATEST_PARENT_EMAILS[pid_str] = normalized
    log.info(
        "parent_email_loaded_from_row",
        extra={"parent_id_hash": hash_id(pid_str), "had_email": True},
    )
    return normalized


def reset_alert_state() -> None:
    """Drop the in-memory email cache and capture buffer. Tests only."""
    _LATEST_PARENT_EMAILS.clear()
    _ALERT_CAPTURES.clear()


def encrypt_email_for_storage(email: str) -> bytes | None:
    """Return the envelope-wrapped form of ``email`` ready for the BYTEA column.

    Centralised here so :mod:`services.auth_service.signup` and
    :mod:`services.auth_service.verify_otp` write the column the same
    way :func:`get_parent_email` reads it. Returns ``None`` for an
    obviously-empty / invalid input so callers can keep the column
    ``NULL`` rather than persisting a useless blob.
    """
    if not email:
        return None
    normalized = email.strip().lower()
    if not normalized:
        return None
    # Lazy import — avoids importing utils.crypto at module load (which in
    # turn would import services.key_manager and pull SERVER_KEK_BASE64
    # validation up to module-load time).
    from utils.crypto import encrypt_with_server_kek  # noqa: PLC0415

    return encrypt_with_server_kek(normalized.encode("utf-8"))


# ---------------------------------------------------------------------------
# Captures (test seam)


def get_alert_captures() -> list[CapturedAlert]:
    """Return a copy of the in-memory ring buffer of recently sent alerts."""
    return list(_ALERT_CAPTURES)


# ---------------------------------------------------------------------------
# Send path


def build_cta_url(child_id: str) -> str:
    """Return the dashboard CTA URL for ``child_id``.

    Built off the first allowed CORS origin (== frontend base) so it works
    in dev (localhost) and prod (real domain).
    """
    settings = get_settings()
    base = settings.cors_origins[0] if settings.cors_origins else "http://localhost:5173"
    return f"{base.rstrip('/')}/parent/dashboard/child/{child_id}/report"


def _build_alert_body(cta: str) -> str:
    return (
        "Your child's weekly Kid Learning Coach report is ready.\n\n"
        "Open the dashboard:\n"
        f"{cta}\n\n"
        "We do not include report content in email — only this link. "
        "Sign in to view it."
    )


async def send_report_ready_alert(
    parent_id: str,
    child_id: str,
    email_provider: EmailProvider,
    db: AsyncSession | None = None,
) -> bool:
    """Queue the generic 'report is ready' email; ``False`` if no address known.

    Body contains NO child data, NO nicknames, NO content fields. Only the
    fixed subject and a CTA URL with the ``child_id`` UUID.

    When ``db`` is provided the lookup falls back to the persistent
    ``parents.alerts_email_encrypted`` column on a cache miss, which is
    the durable fix to Footgun 1. Callers without a session in scope
    can omit it; that path stays cache-only for backwards compatibility.
    """
    if db is not None:
        email = await get_parent_email(parent_id, db)
    else:
        email = get_parent_email_if_known(parent_id)
    if email is None:
        log.info(
            "alert_email_skipped_no_address",
            extra={
                "parent_id_hash": hash_id(parent_id),
                "child_id_hash": hash_id(child_id),
            },
        )
        return False
    cta = build_cta_url(child_id)
    body = _build_alert_body(cta)
    try:
        await email_provider.send_otp(
            to_email=email,
            code=cta,
            purpose=ALERT_PURPOSE,
            ttl_minutes=0,
        )
    except Exception as exc:
        log.warning(
            "alert_email_send_failed",
            extra={
                "parent_id_hash": hash_id(parent_id),
                "child_id_hash": hash_id(child_id),
                "reason": repr(exc)[:120],
            },
        )
        return False
    _ALERT_CAPTURES.append(
        CapturedAlert(
            to_email=email,
            subject=ALERT_SUBJECT,
            body=body,
            parent_id=parent_id,
            child_id=child_id,
            captured_at=datetime.now(UTC),
        )
    )
    log.info(
        "alert_email_queued",
        extra={
            "parent_id_hash": hash_id(parent_id),
            "child_id_hash": hash_id(child_id),
            "provider": _provider_kind(email_provider),
        },
    )
    return True


def _provider_kind(email_provider: EmailProvider) -> str:
    if isinstance(email_provider, LocalCaptureProvider):
        return "local"
    return "remote"
