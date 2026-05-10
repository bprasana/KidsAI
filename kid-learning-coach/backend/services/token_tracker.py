"""Per-call Gemini token + latency tracker.

Every successful Gemini call (real or mocked) is recorded as a
:class:`TokenCall`. Records are:

- **persisted** as a single JSON line to ``logs/audit/tokens.jsonl`` (path
  derived from :class:`utils.config.Settings.audit_log_dir`),
- **kept** in a process-local ring buffer capped at the last 1000 entries
  for fast in-memory analytics,
- **never** carry message / prompt / response content. Only counts, model
  name, latency, and a hashed session/child id.

The JSONL is the durable source of truth: the in-memory ring is a
performance optimisation, not a memory of record.
"""

from __future__ import annotations

import json
import threading
from collections import deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path

from utils.config import get_settings
from utils.logger import get_logger

log = get_logger(__name__)

__all__ = [
    "TokenCall",
    "TokenTracker",
    "get_tracker",
    "MAX_INMEM_ENTRIES",
]

MAX_INMEM_ENTRIES: int = 1000


@dataclass(frozen=True)
class TokenCall:
    """One Gemini call's metadata. NEVER includes prompt/response text."""

    model: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    latency_ms: int
    child_session_hash: str | None
    agent_type: str | None
    timestamp: datetime
    call_kind: str
    extra: dict[str, str | int | float | bool | None] = field(default_factory=dict)


def _serialise(call: TokenCall) -> dict[str, object]:
    """Convert a :class:`TokenCall` to a JSON-safe dict (ISO-8601 timestamp)."""
    payload = asdict(call)
    payload["timestamp"] = call.timestamp.astimezone(UTC).isoformat()
    return payload


def _coerce_int(value: object, default: int = 0) -> int:
    """Best-effort int coercion from JSON-decoded payload values."""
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
            return default
    return default


def _deserialise(row: dict[str, object]) -> TokenCall:
    """Inverse of :func:`_serialise` for re-reading the JSONL."""
    ts_raw = row.get("timestamp")
    ts = datetime.fromisoformat(str(ts_raw)) if isinstance(ts_raw, str) else datetime.now(UTC)
    return TokenCall(
        model=str(row.get("model", "")),
        input_tokens=_coerce_int(row.get("input_tokens")),
        output_tokens=_coerce_int(row.get("output_tokens")),
        cached_tokens=_coerce_int(row.get("cached_tokens")),
        latency_ms=_coerce_int(row.get("latency_ms")),
        child_session_hash=(
            str(row["child_session_hash"])
            if row.get("child_session_hash") is not None
            else None
        ),
        agent_type=str(row["agent_type"]) if row.get("agent_type") is not None else None,
        timestamp=ts,
        call_kind=str(row.get("call_kind", "")),
    )


class TokenTracker:
    """Append-only token ledger with a small in-memory ring buffer."""

    def __init__(self, jsonl_path: Path | None = None) -> None:
        self._inmem: deque[TokenCall] = deque(maxlen=MAX_INMEM_ENTRIES)
        self._lock = threading.Lock()
        self._explicit_path: Path | None = jsonl_path

    def _path(self) -> Path:
        if self._explicit_path is not None:
            return self._explicit_path
        return Path(get_settings().audit_log_dir) / "tokens.jsonl"

    def record(self, call: TokenCall) -> None:
        """Append the record to the JSONL and to the in-memory ring."""
        path = self._path()
        line = json.dumps(_serialise(call), separators=(",", ":"))
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            self._inmem.append(call)
        log.info(
            "gemini_call_recorded",
            extra={
                "model": call.model,
                "call_kind": call.call_kind,
                "latency_ms": call.latency_ms,
                "agent_type": call.agent_type,
                "child_session_hash": call.child_session_hash,
                "tok_in": call.input_tokens,
                "tok_out": call.output_tokens,
                "tok_cached": call.cached_tokens,
            },
        )

    def in_memory(self) -> list[TokenCall]:
        """Snapshot of the ring buffer (newest last)."""
        with self._lock:
            return list(self._inmem)

    def reset(self) -> None:
        """Clear the in-memory ring. Does NOT touch the JSONL on disk."""
        with self._lock:
            self._inmem.clear()

    def daily_summary(self, day: date) -> dict[str, object]:
        """Aggregate counts for ``day`` across the durable JSONL.

        Returns a dict with totals, per-model breakdown, and per-call-kind
        breakdown. Reading from the JSONL (not the ring) is deliberate: the
        ring may have rotated entries out.
        """
        path = self._path()
        if not path.exists():
            return _empty_summary(day)
        rows = self._iter_rows_for_day(path, day)
        return _aggregate(rows, day)

    def _iter_rows_for_day(self, path: Path, day: date) -> Iterable[TokenCall]:
        with path.open("r", encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    row = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                call = _deserialise(row)
                if call.timestamp.astimezone(UTC).date() == day:
                    yield call


def _empty_summary(day: date) -> dict[str, object]:
    return {
        "day": day.isoformat(),
        "total_calls": 0,
        "total_input_tokens": 0,
        "total_output_tokens": 0,
        "total_cached_tokens": 0,
        "by_model": {},
        "by_call_kind": {},
    }


def _aggregate(rows: Iterable[TokenCall], day: date) -> dict[str, object]:
    total_calls = 0
    total_in = 0
    total_out = 0
    total_cached = 0
    by_model: dict[str, dict[str, int]] = {}
    by_kind: dict[str, dict[str, int]] = {}
    for call in rows:
        total_calls += 1
        total_in += call.input_tokens
        total_out += call.output_tokens
        total_cached += call.cached_tokens
        _bump(by_model, call.model, call)
        _bump(by_kind, call.call_kind, call)
    return {
        "day": day.isoformat(),
        "total_calls": total_calls,
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
        "total_cached_tokens": total_cached,
        "by_model": by_model,
        "by_call_kind": by_kind,
    }


def _bump(bucket: dict[str, dict[str, int]], key: str, call: TokenCall) -> None:
    entry = bucket.setdefault(
        key,
        {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cached_tokens": 0},
    )
    entry["calls"] += 1
    entry["input_tokens"] += call.input_tokens
    entry["output_tokens"] += call.output_tokens
    entry["cached_tokens"] += call.cached_tokens


@lru_cache(maxsize=1)
def get_tracker() -> TokenTracker:
    """Return the process-wide :class:`TokenTracker` singleton."""
    return TokenTracker()


def _reset_tracker_for_tests() -> None:
    """Drop the cached tracker so the next ``get_tracker()`` rebuilds it."""
    get_tracker.cache_clear()
