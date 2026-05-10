"""Lazy, fire-and-forget facade over :mod:`services.metrics_service`.

This shim exists so that lifecycle-critical code paths (session start,
session extend, etc.) can record a metric without:

- pulling :mod:`services.metrics_service` into their import graph at
  module-load time, and
- needing to manage their own ``AsyncSession`` for the metric write.

The shim:

- accepts RAW identifiers (caller passes the actual UUID string),
- runs synchronously from the caller's perspective and returns ``None``,
- never raises — every failure is swallowed and logged at warning,
- internally opens its own ``AsyncSession`` and writes via
  :func:`services.metrics_service.record_event`.

PII rules
---------
- Raw identifiers MUST stay strings. They never appear in the metric row;
  ``record_event`` hashes them with :func:`utils.logger.hash_id` before
  insert.
- ``value`` MUST be PII-free. The shim does NOT inspect or filter it;
  callers are responsible for keeping it clean.
"""

from __future__ import annotations

import asyncio
from typing import Any

from utils.logger import get_logger

log = get_logger(__name__)

__all__ = ["record_event"]


def record_event(
    *,
    event_type: str,
    actor_type: str,
    parent_id: str | None = None,
    child_id: str | None = None,
    child_session_id: str | None = None,
    value: dict[str, Any] | None = None,
) -> None:
    """Fire-and-forget metric write.

    No-op (with a debug log) if the metrics module isn't importable,
    if no asyncio loop is running (e.g. from a sync test path), or if
    the underlying write fails. Lifecycle code MUST keep calling this
    even when metrics is in transition.
    """
    try:
        from services import metrics_service  # noqa: PLC0415 - lazy by design
    except (ImportError, ModuleNotFoundError):
        log.debug("metrics_service_unavailable", extra={"event_type": event_type})
        return

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        log.debug(
            "metrics_record_event_no_loop",
            extra={"event_type": event_type},
        )
        return

    loop.create_task(
        _write_event(
            metrics_service,
            event_type=event_type,
            actor_type=actor_type,
            parent_id=parent_id,
            child_id=child_id,
            child_session_id=child_session_id,
            value=value,
        )
    )


async def _write_event(
    metrics_service: Any,
    *,
    event_type: str,
    actor_type: str,
    parent_id: str | None,
    child_id: str | None,
    child_session_id: str | None,
    value: dict[str, Any] | None,
) -> None:
    """Open a fresh session, write the row, commit. Swallow on failure."""
    try:
        from utils.db import SessionLocal  # noqa: PLC0415 - lazy

        async with SessionLocal() as db:
            await metrics_service.record_event(
                db,
                event_type,
                actor_type,
                parent_id=parent_id,
                child_id=child_id,
                child_session_id=child_session_id,
                value=value,
            )
            await db.commit()
    except Exception as exc:  # noqa: BLE001 - shim must never raise
        log.warning(
            "metrics_record_event_failed",
            extra={"event_type": event_type, "reason": repr(exc)[:120]},
        )
