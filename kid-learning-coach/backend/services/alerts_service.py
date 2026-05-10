"""Pending-approval alerts for the parent dashboard.

The parent dashboard polls ``GET /api/dashboard/alerts`` every 10s to
surface pending new-device OTP challenges so the parent can approve them
without leaving the dashboard. This module is the read-side / pure-logic
layer; the route in :mod:`routes.dashboard_routes` is a thin HTTP shell.

Design rules
------------
- READ-ONLY. We never mutate ``otp_challenges`` from this code path —
  approval still goes through ``POST /api/auth/verify-otp``.
- Parent JWT is mandatory at the route layer; this service trusts the
  caller has already authenticated and only needs the resolved Parent +
  the parent's children list.
- Defence in depth: even though we filter by ``OtpChallenge.parent_id``,
  we ALSO match each challenge's ``context_json["child_id_hash"]`` against
  ``hash_id(str(child.id))`` for every child the parent owns. A row that
  doesn't match a known child of THIS parent is silently dropped.
- If the device row referenced by ``context_json["pending_device_id"]``
  was deleted out from under us, the alert is skipped silently.
- ``parent_email_hint`` is ONLY emitted when the in-process
  ``LATEST_PARENT_EMAILS`` cache (populated at parent login — see
  :mod:`services.alert_service`) knows the parent's plaintext email.
  When unknown we return ``None`` so the UI's manual-entry fallback
  kicks in. The hint is masked with :func:`_mask_email_hint`.
- Cap the response at :data:`ALERT_LIMIT` so a pathological flood of
  unconsumed challenges can't blow up the dashboard.

PII discipline
--------------
- Logs only ever include hashed identifiers. Plaintext email is held in
  RAM only for the lifetime of the request; we mask it before it leaves
  the function.
- ``device_id_hash`` returned on the wire is the device row's
  ``fingerprint_hash`` (already a sha256 hex digest); we never expose the
  device UUID to the client.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.db_models import Child, Device, OtpChallenge, Parent
from services.alert_service import get_parent_email_if_known
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

__all__ = [
    "ALERT_LIMIT",
    "compute_pending_alerts",
]

# Hard cap so a stuck poll loop or rate-limit edge case can't return an
# unbounded list. The UI only renders a handful at a time anyway.
ALERT_LIMIT = 50


def _mask_email_hint(email: str | None) -> str | None:
    """Return ``"abc***@domain"`` or ``None`` for an unknown email.

    The first few characters of the local part stay visible so the parent
    recognises which inbox to check; everything else collapses to ``***``.
    For very short local parts (≤ 3 chars) we keep the first char only —
    leaking less is preferable to leaking all of it.
    """
    if not email or "@" not in email:
        return None
    local, _, domain = email.partition("@")
    local = local.strip()
    domain = domain.strip()
    if not local or not domain:
        return None
    visible_count = 1 if len(local) < 3 else 3
    visible = local[:visible_count]
    return f"{visible}***@{domain}"


def _children_by_hash(children: Iterable[Child]) -> dict[str, Child]:
    """Build a ``hash_id(child.id) -> Child`` index for O(1) match-back."""
    return {hash_id(str(child.id)): child for child in children}


async def _load_devices_by_id(
    session: AsyncSession, device_ids: set[uuid.UUID]
) -> dict[uuid.UUID, Device]:
    if not device_ids:
        return {}
    rows = (
        await session.execute(
            select(Device).where(Device.id.in_(list(device_ids)))
        )
    ).scalars().all()
    return {row.id: row for row in rows}


async def compute_pending_alerts(
    session: AsyncSession,
    parent: Parent,
    children: Iterable[Child],
    *,
    now: Any | None = None,
) -> list[dict[str, Any]]:
    """Return wire-ready dicts for every pending new-device approval.

    Parameters
    ----------
    session:
        Open ``AsyncSession`` — the function only reads.
    parent:
        The authenticated parent. Used both for the SQL filter on
        ``OtpChallenge.parent_id`` and for the masked email hint.
    children:
        The parent's children. The function does NOT re-query them; the
        caller already has them in scope (route layer).
    now:
        Optional clock override for tests. When None we use the SQL
        column directly (``expires_at > now()`` semantics) so the timing
        matches Postgres / SQLite without needing a Python-side clock.
    """
    from datetime import UTC, datetime  # local import keeps the module import cheap

    now_dt = now or datetime.now(UTC)

    children_list = list(children)
    by_hash = _children_by_hash(children_list)
    if not by_hash:
        return []

    rows = (
        await session.execute(
            select(OtpChallenge)
            .where(
                and_(
                    OtpChallenge.parent_id == parent.id,
                    OtpChallenge.purpose == "new_device",
                    OtpChallenge.consumed_at.is_(None),
                    OtpChallenge.expires_at > now_dt,
                )
            )
            .order_by(OtpChallenge.created_at.desc())
            .limit(ALERT_LIMIT * 2)  # over-fetch so post-filter still meets cap
        )
    ).scalars().all()

    # First pass: collect candidate (challenge, device_uuid, child) tuples.
    candidates: list[tuple[OtpChallenge, uuid.UUID, Child]] = []
    for row in rows:
        ctx = row.context_json or {}
        if not isinstance(ctx, dict):
            continue
        child_hash = ctx.get("child_id_hash")
        pending_device_id = ctx.get("pending_device_id")
        if not isinstance(child_hash, str) or not isinstance(pending_device_id, str):
            continue
        child = by_hash.get(child_hash)
        if child is None:
            # Defence-in-depth: a row whose hashed child_id doesn't match
            # any of THIS parent's children is dropped silently. Log so we
            # can spot a ownership-leak bug if it ever fires.
            log.warning(
                "alerts_skip_cross_parent_child",
                extra={
                    "parent_id_hash": hash_id(str(parent.id)),
                    "challenge_id_hash": hash_id(str(row.id)),
                },
            )
            continue
        try:
            dev_uuid = uuid.UUID(pending_device_id)
        except (TypeError, ValueError):
            continue
        candidates.append((row, dev_uuid, child))

    devices = await _load_devices_by_id(
        session, {dev_uuid for _, dev_uuid, _ in candidates}
    )

    raw_email = get_parent_email_if_known(str(parent.id))
    email_hint = _mask_email_hint(raw_email)

    out: list[dict[str, Any]] = []
    for challenge, dev_uuid, child in candidates:
        device = devices.get(dev_uuid)
        if device is None:
            # Device row was deleted between minting and this read — skip
            # silently. The challenge will expire on its own; we don't try
            # to clean it up here (this code path is read-only).
            continue
        if not device.fingerprint_hash:
            continue
        out.append(
            {
                "kind": "new_device",
                "child_id": str(child.id),
                "child_nickname_hint": child.nickname_hint,
                "device_id_hash": device.fingerprint_hash,
                "otp_sent_at": challenge.created_at,
                "parent_email_hint": email_hint,
            }
        )
        if len(out) >= ALERT_LIMIT:
            break

    return out
