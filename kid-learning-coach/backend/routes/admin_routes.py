"""Admin-only telemetry endpoints (Phase 9.1).

Two routes, both gated by :func:`require_admin_parent`:

- ``GET /api/admin/metrics?window_days=7|30`` — :class:`AdminMetrics`
- ``GET /api/admin/events?event_type=&since=&limit=`` — raw page of
  ``metric_events`` rows for debugging.

Allow-list: a parent JWT must additionally have its ``parent_id`` in
``Settings.admin_parent_ids``. When that list is empty AND ``ENV=dev``,
every authenticated parent is allowed (a warning is logged on each call
so dev doesn't accidentally ship a config gap).

PII discipline: this router NEVER returns raw email or raw child name.
``MetricEventOut`` only exposes hashed identifiers and the JSON value
column (which the writer already keeps PII-free).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from middleware.auth_middleware import require_parent_jwt
from models.db_models import MetricEvent
from services.metrics_service import AdminMetrics, compute_admin_metrics
from utils.config import get_settings
from utils.db import get_db
from utils.jwt_helpers import ParentClaims
from utils.logger import get_logger

log = get_logger(__name__)

router = APIRouter(prefix="/api/admin", tags=["admin"])


# ---------------------------------------------------------------------------
# Auth dep


async def require_admin_parent(
    parent: ParentClaims = Depends(require_parent_jwt),
) -> ParentClaims:
    """Reject when the calling parent isn't on the admin allow-list.

    Allow-list policy:
    - ``ADMIN_PARENT_IDS`` non-empty → strict allow-list, every env.
    - ``ADMIN_PARENT_IDS`` empty AND ``ENV=dev`` → allow any authenticated
      parent (logs a warning on each call so this isn't silent).
    - Otherwise → 403.
    """
    settings = get_settings()
    allow = settings.admin_parent_ids
    if allow:
        if parent.parent_id in allow:
            return parent
        log.info(
            "admin_route_forbidden",
            extra={"parent_id_hash": parent.parent_id_hash},
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="admin_only"
        )
    if settings.env.lower() == "dev":
        log.warning(
            "admin_allowlist_empty_dev_open_access",
            extra={"parent_id_hash": parent.parent_id_hash},
        )
        return parent
    log.info(
        "admin_route_forbidden_no_allowlist_outside_dev",
        extra={"parent_id_hash": parent.parent_id_hash},
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail="admin_only"
    )


# ---------------------------------------------------------------------------
# Models


class MetricEventOut(BaseModel):
    """Page-row shape for ``GET /api/admin/events``."""

    id: str
    ts: datetime
    event_type: str
    actor_type: str
    parent_id_hash: str | None
    child_id_hash: str | None
    child_session_id_hash: str | None
    value_json: dict[str, Any] | None


class MetricEventsPage(BaseModel):
    """Pagination wrapper for the events page."""

    events: list[MetricEventOut]
    count: int
    has_more: bool


# ---------------------------------------------------------------------------
# Routes


@router.get("/metrics", response_model=AdminMetrics)
async def get_admin_metrics(
    window_days: int = Query(default=7, ge=1, le=90),
    _admin: ParentClaims = Depends(require_admin_parent),
    db: AsyncSession = Depends(get_db),
) -> AdminMetrics:
    """Return :class:`AdminMetrics` over the last ``window_days``."""
    return await compute_admin_metrics(db, window_days=window_days)


@router.get("/events", response_model=MetricEventsPage)
async def list_metric_events(
    event_type: str | None = Query(default=None, max_length=64),
    since: datetime | None = Query(
        default=None,
        description="ISO-8601 timestamp; rows with ts >= since are returned.",
    ),
    limit: int = Query(default=200, ge=1, le=1000),
    _admin: ParentClaims = Depends(require_admin_parent),
    db: AsyncSession = Depends(get_db),
) -> MetricEventsPage:
    """Paginated raw ``metric_events`` rows for debugging.

    Defaults to the most recent ``limit`` rows in the last 7 days when no
    explicit ``since`` is given (avoids accidentally scanning the entire
    table on a hot endpoint).
    """
    if since is None:
        since = datetime.now(UTC) - timedelta(days=7)
    elif since.tzinfo is None:
        since = since.replace(tzinfo=UTC)

    stmt = select(MetricEvent).where(MetricEvent.ts >= since)
    if event_type:
        stmt = stmt.where(MetricEvent.event_type == event_type)
    stmt = stmt.order_by(MetricEvent.ts.desc()).limit(limit + 1)

    res = await db.execute(stmt)
    rows = list(res.scalars().all())
    has_more = len(rows) > limit
    rows = rows[:limit]

    out: list[MetricEventOut] = []
    for r in rows:
        out.append(
            MetricEventOut(
                id=str(r.id),
                ts=r.ts,
                event_type=r.event_type,
                actor_type=r.actor_type,
                parent_id_hash=r.parent_id_hash,
                child_id_hash=r.child_id_hash,
                child_session_id_hash=r.child_session_id_hash,
                value_json=r.value_json,
            )
        )
    return MetricEventsPage(events=out, count=len(out), has_more=has_more)
