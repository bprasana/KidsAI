"""Unit tests for ``services.token_tracker`` (DA-6)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from services.token_tracker import (
    MAX_INMEM_ENTRIES,
    TokenCall,
    TokenTracker,
)


def _make_call(
    *,
    when: datetime,
    model: str = "gemini-2.5-flash",
    kind: str = "chat_stream",
    in_tok: int = 100,
    out_tok: int = 50,
    cached_tok: int = 20,
) -> TokenCall:
    return TokenCall(
        model=model,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cached_tokens=cached_tok,
        latency_ms=350,
        child_session_hash="abcdef123456",
        agent_type="kid_buddy",
        timestamp=when,
        call_kind=kind,
    )


def test_record_persists_to_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "tokens.jsonl"
    tracker = TokenTracker(jsonl_path=path)
    now = datetime.now(UTC)
    tracker.record(_make_call(when=now))
    tracker.record(_make_call(when=now, model="gemini-2.5-pro", kind="compile"))
    assert path.exists()
    lines = [line for line in path.read_text().splitlines() if line.strip()]
    assert len(lines) == 2
    payloads = [json.loads(line) for line in lines]
    assert payloads[0]["model"] == "gemini-2.5-flash"
    assert payloads[0]["call_kind"] == "chat_stream"
    assert payloads[0]["input_tokens"] == 100
    assert payloads[1]["model"] == "gemini-2.5-pro"
    assert "timestamp" in payloads[0]


def test_record_writes_no_message_content(tmp_path: Path) -> None:
    """Sanity guard: nothing in the persisted JSONL should ever look like prompt text."""
    path = tmp_path / "tokens.jsonl"
    tracker = TokenTracker(jsonl_path=path)
    tracker.record(_make_call(when=datetime.now(UTC)))
    raw = path.read_text()
    forbidden = ("prompt", "transcript", "message", "content")
    for term in forbidden:
        assert term not in raw.lower(), f"{term!r} surfaced in tokens.jsonl"


def test_daily_summary_aggregates_across_records(tmp_path: Path) -> None:
    path = tmp_path / "tokens.jsonl"
    tracker = TokenTracker(jsonl_path=path)
    today = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    tracker.record(_make_call(when=today, in_tok=100, out_tok=50, cached_tok=10))
    tracker.record(
        _make_call(
            when=today + timedelta(minutes=5),
            in_tok=200,
            out_tok=70,
            cached_tok=20,
            model="gemini-2.5-pro",
            kind="compile",
        )
    )
    tracker.record(
        _make_call(when=today + timedelta(minutes=10), in_tok=10, out_tok=5, cached_tok=0)
    )
    summary = tracker.daily_summary(today.date())
    assert summary["total_calls"] == 3
    assert summary["total_input_tokens"] == 310
    assert summary["total_output_tokens"] == 125
    assert summary["total_cached_tokens"] == 30
    by_model = summary["by_model"]
    assert isinstance(by_model, dict)
    assert by_model["gemini-2.5-flash"]["calls"] == 2
    assert by_model["gemini-2.5-pro"]["calls"] == 1
    assert by_model["gemini-2.5-pro"]["input_tokens"] == 200
    by_kind = summary["by_call_kind"]
    assert isinstance(by_kind, dict)
    assert by_kind["chat_stream"]["calls"] == 2
    assert by_kind["compile"]["calls"] == 1


def test_daily_summary_for_day_with_no_records(tmp_path: Path) -> None:
    path = tmp_path / "tokens.jsonl"
    tracker = TokenTracker(jsonl_path=path)
    summary = tracker.daily_summary(datetime.now(UTC).date())
    assert summary["total_calls"] == 0
    assert summary["by_model"] == {}


def test_daily_summary_filters_other_days(tmp_path: Path) -> None:
    path = tmp_path / "tokens.jsonl"
    tracker = TokenTracker(jsonl_path=path)
    today = datetime.now(UTC).replace(hour=10, minute=0, second=0, microsecond=0)
    yesterday = today - timedelta(days=1)
    tracker.record(_make_call(when=today, in_tok=100))
    tracker.record(_make_call(when=yesterday, in_tok=999))
    summary = tracker.daily_summary(today.date())
    assert summary["total_calls"] == 1
    assert summary["total_input_tokens"] == 100


def test_in_memory_capped_but_jsonl_keeps_all(tmp_path: Path) -> None:
    path = tmp_path / "tokens.jsonl"
    tracker = TokenTracker(jsonl_path=path)
    now = datetime.now(UTC)
    total = MAX_INMEM_ENTRIES + 50
    for index in range(total):
        tracker.record(_make_call(when=now + timedelta(seconds=index)))
    assert len(tracker.in_memory()) == MAX_INMEM_ENTRIES
    persisted = [line for line in path.read_text().splitlines() if line.strip()]
    assert len(persisted) == total
    summary = tracker.daily_summary(now.date())
    assert summary["total_calls"] == total


def test_reset_clears_in_memory_only(tmp_path: Path) -> None:
    path = tmp_path / "tokens.jsonl"
    tracker = TokenTracker(jsonl_path=path)
    now = datetime.now(UTC)
    tracker.record(_make_call(when=now))
    tracker.record(_make_call(when=now))
    assert len(tracker.in_memory()) == 2
    persisted_before = path.read_text()
    tracker.reset()
    assert tracker.in_memory() == []
    persisted_after = path.read_text()
    assert persisted_before == persisted_after
    summary = tracker.daily_summary(now.date())
    assert summary["total_calls"] == 2


def test_record_handles_concurrent_appends(tmp_path: Path) -> None:
    """Defensive: simple sanity that a thread lock guards JSONL append."""
    import threading

    path = tmp_path / "tokens.jsonl"
    tracker = TokenTracker(jsonl_path=path)
    now = datetime.now(UTC)

    def _worker() -> None:
        for _ in range(10):
            tracker.record(_make_call(when=now))

    threads = [threading.Thread(target=_worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    lines = [line for line in path.read_text().splitlines() if line.strip()]
    assert len(lines) == 80
    for line in lines:
        json.loads(line)


@pytest.fixture
def reset_tracker_singleton() -> None:
    """Helper fixture for tests that touch the singleton (currently unused)."""
    return None
