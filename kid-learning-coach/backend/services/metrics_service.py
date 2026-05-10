"""Phase 9.1 — admin metrics + kid-feedback aggregation service.

Two writes, two reads:

- :func:`record_event` — append-only writer for the new ``metric_events``
  ledger. The only place that knows what may go in ``value_json``.
- :func:`compute_admin_metrics` — read-side aggregator that builds the
  :class:`AdminMetrics` payload served by ``GET /api/admin/metrics``.
- :func:`compute_parent_feedback_summary` — child-scoped subset for the
  parent dashboard (``GET /api/dashboard/feedback``).
- A :func:`register_session_metrics_callback` boot-up hook that wires
  ``services.auth_service.register_child_session_callback`` so every new
  child session emits a ``child_session_started`` metric event. This is
  the source of truth the DAU/WAU computation reads from.

PII discipline:

- ``record_event`` ALWAYS hashes raw UUIDs through :func:`utils.logger.hash_id`.
  Callers pass plain UUIDs / strings; this module is the boundary.
- ``value_json`` MUST stay small + non-PII (counts, durations, purpose
  labels, status codes). The writer doesn't try to enforce schema, but the
  call sites in this codebase only emit clean dicts.
- All log calls use ``hash_id`` of identifiers — never raw values.

Portability: queries must work on both Postgres (JSONB) and SQLite (JSON
TypeDecorator). We avoid ``.astext`` and JSONB containment ops; nested
predicates are filtered Python-side after a small SQL pre-filter.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import and_, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from config.safety_settings import GEMINI_PRICE_TABLE, gemini_price_family
from models.db_models import (
    AuditLogEntry,
    ChildSession,
    KidFeedback,
    MetricEvent,
    OtpChallenge,
)
from utils.config import get_settings
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

__all__ = [
    "ActorType",
    "AdminMetrics",
    "EventTypes",
    "FeedbackSentimentSummary",
    "ParentFeedbackSummary",
    "SessionsPerDayBucket",
    "TokenSpendByCallKind",
    "compute_admin_metrics",
    "compute_parent_feedback_summary",
    "ensure_session_metrics_callback_registered",
    "record_event",
]

# ---------------------------------------------------------------------------
# Constants

ActorType = str  # one of: "system" | "parent" | "child"


class EventTypes:
    """Stable string labels for ``metric_events.event_type``.

    Keep this list small and meaningful — the admin dashboard and metrics
    aggregator both depend on these strings being stable.
    """

    CHILD_SESSION_STARTED = "child_session_started"
    SESSION_EXTENDED = "session_extended"  # owned by sibling lifecycle agent
    OTP_SENT = "otp_sent"
    OTP_VERIFY_SUCCESS = "otp_verify_success"
    OTP_VERIFY_FAIL = "otp_verify_fail"
    OTP_RATE_LIMITED = "otp_rate_limited"
    KID_FEEDBACK_RECORDED = "kid_feedback_recorded"


_ERROR_EVENT_SUFFIXES: tuple[str, ...] = ("_error", "_errored", "_failed", "_fail")


# ---------------------------------------------------------------------------
# Pydantic response shapes


class SessionsPerDayBucket(BaseModel):
    """One day of session-count history for the admin metrics chart."""

    date: date
    count: int


class TokenSpendByCallKind(BaseModel):
    """Per-call-kind token totals sourced from ``logs/audit/tokens.jsonl``."""

    call_kind: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    calls: int


class FeedbackSentimentSummary(BaseModel):
    """Aggregated kid-feedback distribution for the admin dashboard."""

    start_mood_counts: dict[str, int] = Field(default_factory=dict)
    turn_reaction_counts: dict[str, int] = Field(default_factory=dict)
    end_reflection_avg_rating: float | None = None
    end_reflection_count: int = 0
    total_feedback_rows: int = 0


class AdminMetrics(BaseModel):
    """Payload for ``GET /api/admin/metrics``."""

    window_days: int
    window_start: datetime
    window_end: datetime

    dau: int
    wau: int

    sessions_total: int
    sessions_per_day: list[SessionsPerDayBucket]
    avg_session_minutes: float | None

    gemini_tokens_in_total: int
    gemini_tokens_out_total: int
    gemini_tokens_by_call_kind: list[TokenSpendByCallKind]
    gemini_estimated_cost_usd: float

    otp_success_rate: float | None
    otp_send_count: int
    new_device_otp_count: int

    error_rate: float | None
    error_event_count: int
    audit_event_count: int

    feedback_sentiment_summary: FeedbackSentimentSummary


class ParentFeedbackSummary(BaseModel):
    """Child-scoped subset of feedback aggregations for the parent dashboard."""

    child_id: str
    window_days: int
    window_start: datetime
    window_end: datetime

    total_feedback_rows: int
    start_mood_counts: dict[str, int]
    turn_reaction_counts: dict[str, int]
    end_reflection_avg_rating: float | None
    end_reflection_count: int


# ---------------------------------------------------------------------------
# Writer


def _coerce_hash(value: object) -> str | None:
    """Return ``hash_id(str(value))`` or ``None`` when value is missing."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return hash_id(text)


async def record_event(
    db: AsyncSession,
    event_type: str,
    actor_type: ActorType,
    *,
    parent_id: str | uuid.UUID | None = None,
    child_id: str | uuid.UUID | None = None,
    child_session_id: str | uuid.UUID | None = None,
    value: dict[str, Any] | None = None,
) -> MetricEvent:
    """Append one ``metric_events`` row.

    Caller passes plain identifiers; this function hashes them. Keeps
    ``value_json`` exactly as provided (callers must keep it PII-free).

    Does NOT commit: callers either commit themselves (when wrapping
    other writes in the same transaction) or call this from a callback
    that owns a fresh ``AsyncSession``. This mirrors the existing
    ``services.auth_service._audit`` pattern.
    """
    row = MetricEvent(
        event_type=event_type,
        actor_type=actor_type,
        parent_id_hash=_coerce_hash(parent_id),
        child_id_hash=_coerce_hash(child_id),
        child_session_id_hash=_coerce_hash(child_session_id),
        value_json=value,
    )
    db.add(row)
    await db.flush()
    return row


# ---------------------------------------------------------------------------
# Read-side aggregations


def _now() -> datetime:
    return datetime.now(UTC)


async def _count_distinct_parent_id_hashes(
    db: AsyncSession,
    *,
    event_type: str,
    since: datetime,
) -> int:
    """Distinct parent_id_hash count for one event_type in the window."""
    res = await db.execute(
        select(MetricEvent.parent_id_hash)
        .where(
            and_(
                MetricEvent.event_type == event_type,
                MetricEvent.ts >= since,
                MetricEvent.parent_id_hash.is_not(None),
            )
        )
        .distinct()
    )
    rows = res.scalars().all()
    return len(rows)


async def _sessions_per_day(
    db: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
) -> list[SessionsPerDayBucket]:
    """Count rows in ``child_sessions`` bucketed by UTC start date.

    Bucketing is done in Python so the query stays portable between
    Postgres and SQLite.
    """
    res = await db.execute(
        select(ChildSession.started_at).where(
            and_(
                ChildSession.started_at >= window_start,
                ChildSession.started_at < window_end,
            )
        )
    )
    counts: Counter[date] = Counter()
    for ts in res.scalars().all():
        if ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        counts[ts.astimezone(UTC).date()] += 1
    # ``window_end`` is "now" — its date IS the most recent bucket. Use
    # +1 day so the range includes that final day.
    days = _date_range(window_start.date(), window_end.date() + timedelta(days=1))
    return [SessionsPerDayBucket(date=d, count=counts.get(d, 0)) for d in days]


def _date_range(start: date, end_exclusive: date) -> list[date]:
    if end_exclusive <= start:
        return [start]
    out: list[date] = []
    cur = start
    while cur < end_exclusive:
        out.append(cur)
        cur = cur + timedelta(days=1)
    return out


async def _sessions_total_and_avg_minutes(
    db: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
) -> tuple[int, float | None]:
    """``(sessions_total, avg_session_minutes)`` over the window.

    Counts every child_sessions row that *started* in the window (we use
    the start time for both bucketing and avg-duration; the duration is
    ``ended_at - started_at`` for ended sessions, ``ends_at - started_at``
    otherwise).
    """
    res = await db.execute(
        select(ChildSession.started_at, ChildSession.ends_at, ChildSession.ended_at)
        .where(
            and_(
                ChildSession.started_at >= window_start,
                ChildSession.started_at < window_end,
            )
        )
    )
    durations: list[float] = []
    total = 0
    for started, ends, ended in res.all():
        total += 1
        if started is None:
            continue
        finish = ended or ends
        if finish is None:
            continue
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        if finish.tzinfo is None:
            finish = finish.replace(tzinfo=UTC)
        delta_min = max((finish - started).total_seconds() / 60.0, 0.0)
        durations.append(delta_min)
    avg = sum(durations) / len(durations) if durations else None
    return total, avg


@dataclass(frozen=True)
class _TokenWindowTotals:
    """Internal accumulator for tokens.jsonl aggregation."""

    input_total: int
    output_total: int
    by_kind: dict[str, dict[str, int]]
    cost_usd: float


def _read_token_jsonl(path: Path, since: datetime) -> Iterable[dict[str, Any]]:
    """Stream rows from ``tokens.jsonl`` newer than ``since`` (best-effort).

    Skips malformed lines silently; this is a metrics endpoint, not a
    correctness primitive.
    """
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                row = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            ts_raw = row.get("timestamp")
            if not isinstance(ts_raw, str):
                continue
            try:
                ts = datetime.fromisoformat(ts_raw)
            except ValueError:
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            if ts < since:
                continue
            yield row


def _aggregate_token_window(path: Path, since: datetime) -> _TokenWindowTotals:
    in_total = 0
    out_total = 0
    by_kind: dict[str, dict[str, int]] = {}
    cost = 0.0
    for row in _read_token_jsonl(path, since):
        in_tok = _safe_int(row.get("input_tokens"))
        out_tok = _safe_int(row.get("output_tokens"))
        cached = _safe_int(row.get("cached_tokens"))
        kind = str(row.get("call_kind") or "unknown")
        model = str(row.get("model") or "")
        in_total += in_tok
        out_total += out_tok
        bucket = by_kind.setdefault(
            kind,
            {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "calls": 0},
        )
        bucket["input_tokens"] += in_tok
        bucket["output_tokens"] += out_tok
        bucket["cached_tokens"] += cached
        bucket["calls"] += 1
        family = gemini_price_family(model)
        prices = GEMINI_PRICE_TABLE.get(family)
        if prices is not None:
            cost += (in_tok / 1_000_000.0) * prices["input_per_m"]
            cost += (out_tok / 1_000_000.0) * prices["output_per_m"]
    return _TokenWindowTotals(
        input_total=in_total,
        output_total=out_total,
        by_kind=by_kind,
        cost_usd=round(cost, 6),
    )


def _safe_int(value: object) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


async def _otp_window_counts(
    db: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
) -> tuple[int, int, int, float | None]:
    """Returns (otp_send_count, new_device_otp_count, consumed_count,
    success_rate) over the window.

    ``otp_send_count`` is every OTP issued in the window (all purposes).
    ``new_device_otp_count`` is the subset with purpose='new_device'.
    ``success_rate`` = consumed_in_window / issued_in_window (None if
    nothing was issued).
    """
    issued_res = await db.execute(
        select(OtpChallenge.purpose, OtpChallenge.consumed_at).where(
            and_(
                OtpChallenge.created_at >= window_start,
                OtpChallenge.created_at < window_end,
            )
        )
    )
    issued = 0
    new_device = 0
    consumed = 0
    for purpose, consumed_at in issued_res.all():
        issued += 1
        if purpose == "new_device":
            new_device += 1
        if consumed_at is not None:
            consumed += 1
    success_rate = (consumed / issued) if issued > 0 else None
    return issued, new_device, consumed, success_rate


async def _audit_error_rate(
    db: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
) -> tuple[int, int, float | None]:
    """Returns (error_event_count, total_event_count, error_rate)."""
    res = await db.execute(
        select(AuditLogEntry.event).where(
            and_(
                AuditLogEntry.ts >= window_start,
                AuditLogEntry.ts < window_end,
            )
        )
    )
    total = 0
    errors = 0
    for (event,) in res.all():
        total += 1
        ev = (event or "").lower()
        if any(ev.endswith(suffix) for suffix in _ERROR_EVENT_SUFFIXES):
            errors += 1
    rate = (errors / total) if total > 0 else None
    return errors, total, rate


async def _feedback_sentiment_summary(
    db: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
    child_id: uuid.UUID | None = None,
) -> FeedbackSentimentSummary:
    """Aggregate kid_feedback rows in the window.

    All JSON inspection is done in Python (the ``_JSONType`` decorator does
    not expose Postgres' ``.astext`` operator on SQLite).
    """
    stmt = select(KidFeedback.kind, KidFeedback.payload_json).where(
        and_(
            KidFeedback.ts >= window_start,
            KidFeedback.ts < window_end,
        )
    )
    if child_id is not None:
        stmt = stmt.where(KidFeedback.child_id == child_id)
    res = await db.execute(stmt)

    start_mood_counts: Counter[str] = Counter()
    turn_reaction_counts: Counter[str] = Counter()
    rating_total = 0.0
    rating_count = 0
    total = 0
    for kind, payload in res.all():
        total += 1
        if not isinstance(payload, dict):
            continue
        if kind == "start_mood":
            mood = str(payload.get("mood", "")).strip().lower()
            if mood:
                start_mood_counts[mood] += 1
        elif kind == "turn_reaction":
            reaction = str(payload.get("reaction", "")).strip().lower()
            if reaction:
                turn_reaction_counts[reaction] += 1
        elif kind == "end_reflection":
            try:
                rating = float(payload.get("rating", 0))
            except (TypeError, ValueError):
                continue
            if 0 <= rating <= 5:
                rating_total += rating
                rating_count += 1
    avg = (rating_total / rating_count) if rating_count > 0 else None
    return FeedbackSentimentSummary(
        start_mood_counts=dict(start_mood_counts),
        turn_reaction_counts=dict(turn_reaction_counts),
        end_reflection_avg_rating=avg,
        end_reflection_count=rating_count,
        total_feedback_rows=total,
    )


# ---------------------------------------------------------------------------
# Public read API


async def compute_admin_metrics(
    db: AsyncSession,
    *,
    window_days: int,
) -> AdminMetrics:
    """Build the :class:`AdminMetrics` payload for the admin dashboard.

    ``window_days`` controls the ``sessions_per_day`` / token-spend / OTP /
    error-rate / feedback-sentiment windows. DAU is always the trailing
    24h and WAU is always the trailing 7d regardless of ``window_days``
    (those names have well-known semantics).
    """
    if window_days <= 0:
        window_days = 7
    window_end = _now()
    window_start = window_end - timedelta(days=window_days)
    dau_since = window_end - timedelta(days=1)
    wau_since = window_end - timedelta(days=7)

    dau = await _count_distinct_parent_id_hashes(
        db, event_type=EventTypes.CHILD_SESSION_STARTED, since=dau_since
    )
    wau = await _count_distinct_parent_id_hashes(
        db, event_type=EventTypes.CHILD_SESSION_STARTED, since=wau_since
    )
    sessions_total, avg_minutes = await _sessions_total_and_avg_minutes(
        db, window_start=window_start, window_end=window_end
    )
    per_day = await _sessions_per_day(
        db, window_start=window_start, window_end=window_end
    )
    otp_send, new_dev, _consumed, otp_rate = await _otp_window_counts(
        db, window_start=window_start, window_end=window_end
    )
    err_count, total_events, err_rate = await _audit_error_rate(
        db, window_start=window_start, window_end=window_end
    )
    sentiment = await _feedback_sentiment_summary(
        db, window_start=window_start, window_end=window_end
    )

    token_path = Path(get_settings().audit_log_dir) / "tokens.jsonl"
    tokens = _aggregate_token_window(token_path, window_start)
    by_kind = [
        TokenSpendByCallKind(
            call_kind=kind,
            input_tokens=row["input_tokens"],
            output_tokens=row["output_tokens"],
            cached_tokens=row["cached_tokens"],
            calls=row["calls"],
        )
        for kind, row in sorted(tokens.by_kind.items())
    ]

    return AdminMetrics(
        window_days=window_days,
        window_start=window_start,
        window_end=window_end,
        dau=dau,
        wau=wau,
        sessions_total=sessions_total,
        sessions_per_day=per_day,
        avg_session_minutes=avg_minutes,
        gemini_tokens_in_total=tokens.input_total,
        gemini_tokens_out_total=tokens.output_total,
        gemini_tokens_by_call_kind=by_kind,
        gemini_estimated_cost_usd=tokens.cost_usd,
        otp_success_rate=otp_rate,
        otp_send_count=otp_send,
        new_device_otp_count=new_dev,
        error_rate=err_rate,
        error_event_count=err_count,
        audit_event_count=total_events,
        feedback_sentiment_summary=sentiment,
    )


async def compute_parent_feedback_summary(
    db: AsyncSession,
    parent_id: str | uuid.UUID,  # noqa: ARG001 — kept for symmetry / future scoping
    child_id: str | uuid.UUID,
    window_days: int,
) -> ParentFeedbackSummary:
    """Child-scoped feedback aggregation for the parent dashboard.

    The parent_id arg is intentionally kept in the signature so the route
    layer can pass it without re-shaping; ownership of ``child_id`` by
    ``parent_id`` is enforced at the route layer (see
    ``routes.feedback_routes.get_dashboard_feedback``).
    """
    if window_days <= 0:
        window_days = 30
    window_end = _now()
    window_start = window_end - timedelta(days=window_days)
    try:
        cid = child_id if isinstance(child_id, uuid.UUID) else uuid.UUID(str(child_id))
    except ValueError as exc:
        raise ValueError("invalid_child_id") from exc
    sentiment = await _feedback_sentiment_summary(
        db,
        window_start=window_start,
        window_end=window_end,
        child_id=cid,
    )
    return ParentFeedbackSummary(
        child_id=str(cid),
        window_days=window_days,
        window_start=window_start,
        window_end=window_end,
        total_feedback_rows=sentiment.total_feedback_rows,
        start_mood_counts=sentiment.start_mood_counts,
        turn_reaction_counts=sentiment.turn_reaction_counts,
        end_reflection_avg_rating=sentiment.end_reflection_avg_rating,
        end_reflection_count=sentiment.end_reflection_count,
    )


# ---------------------------------------------------------------------------
# child_session_started callback — wires us to auth_service


_CALLBACK_REGISTERED = False


def _on_child_session_created(
    child_session_id: uuid.UUID,
    child_id: uuid.UUID,
    ends_at: datetime,  # noqa: ARG001 — accepted for callback signature stability
) -> None:
    """Sync hook fired by ``auth_service.start_child_session``.

    Schedules an asyncio task that opens its own ``AsyncSession`` to
    write the ``child_session_started`` metric event. Best-effort:
    failures must NEVER break the session-start path (we only log).
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        log.info(
            "metrics_session_callback_no_loop",
            extra={
                "child_id_hash": hash_id(str(child_id)),
                "child_session_id_hash": hash_id(str(child_session_id)),
            },
        )
        return
    loop.create_task(_async_record_session_start(child_session_id, child_id))


async def _async_record_session_start(
    child_session_id: uuid.UUID,
    child_id: uuid.UUID,
) -> None:
    from models.db_models import Child  # local to avoid cycles
    from utils.db import SessionLocal

    try:
        async with SessionLocal() as db:
            parent_id_str: str | None = None
            try:
                child_row = await db.get(Child, child_id)
                if child_row is not None:
                    parent_id_str = str(child_row.parent_id)
            except SQLAlchemyError as exc:
                log.warning(
                    "metrics_session_parent_lookup_failed",
                    extra={
                        "child_id_hash": hash_id(str(child_id)),
                        "reason": repr(exc)[:120],
                    },
                )
            await record_event(
                db,
                EventTypes.CHILD_SESSION_STARTED,
                "child",
                parent_id=parent_id_str,
                child_id=str(child_id),
                child_session_id=str(child_session_id),
                value={"source": "auth_service.start_child_session"},
            )
            await db.commit()
    except Exception as exc:  # noqa: BLE001 - never fail the session path
        log.warning(
            "metrics_session_event_write_failed",
            extra={
                "child_id_hash": hash_id(str(child_id)),
                "child_session_id_hash": hash_id(str(child_session_id)),
                "reason": repr(exc)[:120],
            },
        )


def ensure_session_metrics_callback_registered() -> None:
    """Idempotent: registers the child-session callback exactly once."""
    global _CALLBACK_REGISTERED
    if _CALLBACK_REGISTERED:
        return
    from services import auth_service  # local import to avoid cycles

    auth_service.register_child_session_callback(_on_child_session_created)
    _CALLBACK_REGISTERED = True


def _reset_callback_for_tests() -> None:
    """Test seam — drop the registration flag (does NOT unregister the cb)."""
    global _CALLBACK_REGISTERED
    _CALLBACK_REGISTERED = False
