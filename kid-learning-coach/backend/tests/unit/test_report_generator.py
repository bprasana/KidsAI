"""Unit tests for ``services.report_generator`` (DA-8)."""

from __future__ import annotations

import json
import os
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from services.context_cache import ContextCache
from services.encryption_service import decrypt_file_from_path
from services.gemini_client import (
    GeminiClient,
    MockGeminiTransport,
    StructuredResult,
)
from services.report_generator import (
    REPORT_PAGE_NAME,
    WeeklyReport,
    encrypt_report_to_disk,
    generate_weekly_report,
)
from services.token_tracker import TokenTracker
from services.wiki_store import WikiStore

_TODAY = date(2026, 5, 8)


# ---------------------------------------------------------------------------
# Mocks


class _PayloadMockTransport(MockGeminiTransport):
    """Mock transport that returns a configurable structured payload (or raises)."""

    def __init__(self) -> None:
        super().__init__()
        self.payload: dict[str, Any] | None = None
        self.raise_on_compile: BaseException | None = None
        self.compile_calls: int = 0

    async def structured_output(
        self,
        model: str,
        contents: list[dict[str, Any]],
        system_instruction: str,
        response_schema: dict[str, Any],
        cache_id: str | None,
    ) -> StructuredResult:
        self.call_count_structured += 1
        self.compile_calls += 1
        if self.raise_on_compile is not None:
            raise self.raise_on_compile
        if self.payload is None:
            return await super().structured_output(
                model, contents, system_instruction, response_schema, cache_id
            )
        return StructuredResult(
            data=self.payload, input_tokens=10, output_tokens=20, cached_tokens=0
        )


# ---------------------------------------------------------------------------
# Fixtures


@pytest.fixture
def child_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture
def child_key() -> bytes:
    return os.urandom(32)


@pytest.fixture
def wiki_store(tmp_path: Path) -> WikiStore:
    return WikiStore(tmp_path)


@pytest.fixture
def transport() -> _PayloadMockTransport:
    return _PayloadMockTransport()


@pytest.fixture
def gemini(transport: _PayloadMockTransport, tmp_path: Path) -> GeminiClient:
    tracker = TokenTracker(jsonl_path=tmp_path / "tokens.jsonl")
    return GeminiClient(transport=transport, cache=ContextCache(), tracker=tracker)


# ---------------------------------------------------------------------------
# Helpers


def _seed_wiki_pages(
    wiki_store: WikiStore,
    child_id: uuid.UUID,
    child_key: bytes,
    *,
    sessions: int = 2,
    minutes_each: int = 25,
) -> None:
    """Write a minimal but realistic wiki to the encrypted store."""
    today = _TODAY.isoformat()
    log_lines = ["# Session Log\n"]
    for i in range(sessions):
        d = (_TODAY - timedelta(days=i)).isoformat()
        log_lines.append(f"- {d} — {minutes_each} min — talked about volcanoes")
    wiki_store.write_page(
        child_id, "session-log.md", "\n".join(log_lines) + "\n", child_key
    )
    wiki_store.write_page(
        child_id, "profile.md", "# Profile\n- **Nickname**: Sparky\n", child_key
    )
    wiki_store.write_page(
        child_id,
        "learning-state.md",
        f"# Learning State\n\n- fractions — developing — last touched {today} — note\n",
        child_key,
    )
    wiki_store.write_page(
        child_id,
        "interests.md",
        f"# Interests\n\n- volcanoes — first mentioned {today}, last referenced {today}, notes\n",
        child_key,
    )
    wiki_store.write_page(child_id, "strengths.md", "# Strengths\n", child_key)
    wiki_store.write_page(
        child_id,
        "index.md",
        "# Wiki Index\n\n## Pages\n- **profile.md**\n- **interests.md**\n"
        "- **learning-state.md**\n- **strengths.md**\n- **session-log.md**\n",
        child_key,
    )


_VALID_REPORT_PAYLOAD: dict[str, Any] = {
    "week_summary": {
        "topics_covered": ["fractions", "volcanoes"],
        "session_count": 3,
        "total_minutes": 75,
        "headline": "A curious week with a great volcano question.",
    },
    "curiosity_highlights": [
        {"question": "Why is lava red?", "context": "during volcano discussion"}
    ],
    "exhibited_strengths": [
        {"strength": "asks great clarifying questions", "moment": "math practice"}
    ],
    "progress_updates": [
        {"topic": "fractions", "from": "learning", "to": "developing", "direction": "up"}
    ],
    "suggested_conversation_starters": ["Ask about volcanoes!"],
    "notes_for_parent": [{"kind": "celebrate", "text": "Lots of curiosity this week."}],
}


# ---------------------------------------------------------------------------
# happy path


async def test_happy_path_returns_payload_and_roundtrips_to_disk(
    tmp_path: Path,
    child_id: uuid.UUID,
    child_key: bytes,
    wiki_store: WikiStore,
    transport: _PayloadMockTransport,
    gemini: GeminiClient,
) -> None:
    _seed_wiki_pages(wiki_store, child_id, child_key)
    transport.payload = _VALID_REPORT_PAYLOAD

    report = await generate_weekly_report(
        child_id, child_key, wiki_store, gemini=gemini, today=_TODAY
    )
    assert isinstance(report, WeeklyReport)
    assert report.payload["week_summary"]["headline"].startswith("A curious")
    assert transport.compile_calls == 1

    # encrypt + decrypt roundtrip
    dest = encrypt_report_to_disk(child_id, child_key, report, tmp_path)
    assert dest.name == f"{REPORT_PAGE_NAME}.enc"
    plaintext = decrypt_file_from_path(dest, child_key).decode("utf-8")
    parsed = json.loads(plaintext)
    assert parsed["child_id"] == str(child_id)
    assert parsed["payload"]["week_summary"]["session_count"] == 3


# ---------------------------------------------------------------------------
# fallback when Gemini transport raises


async def test_gemini_failure_falls_back_to_skeleton_report(
    child_id: uuid.UUID,
    child_key: bytes,
    wiki_store: WikiStore,
    transport: _PayloadMockTransport,
    gemini: GeminiClient,
) -> None:
    _seed_wiki_pages(wiki_store, child_id, child_key, sessions=2, minutes_each=20)
    transport.raise_on_compile = RuntimeError("simulated 500 from Gemini")

    report = await generate_weekly_report(
        child_id, child_key, wiki_store, gemini=gemini, today=_TODAY
    )
    summary = report.payload["week_summary"]
    assert summary["session_count"] == 2
    assert summary["total_minutes"] == 40
    assert summary["headline"].startswith("Quiet week")
    assert report.payload["curiosity_highlights"] == []


async def test_no_gemini_returns_skeleton_report(
    child_id: uuid.UUID,
    child_key: bytes,
    wiki_store: WikiStore,
) -> None:
    _seed_wiki_pages(wiki_store, child_id, child_key, sessions=1, minutes_each=15)
    report = await generate_weekly_report(
        child_id, child_key, wiki_store, gemini=None, today=_TODAY
    )
    summary = report.payload["week_summary"]
    assert summary["session_count"] == 1
    assert summary["total_minutes"] == 15


async def test_skeleton_ignores_session_log_entries_older_than_a_week(
    child_id: uuid.UUID,
    child_key: bytes,
    wiki_store: WikiStore,
) -> None:
    """A 30-day-old session-log entry must NOT be counted as 'this week'."""
    today = _TODAY.isoformat()
    long_ago = (_TODAY - timedelta(days=30)).isoformat()
    wiki_store.write_page(
        child_id,
        "session-log.md",
        (
            "# Session Log\n\n"
            f"- {today} — 25 min — recent entry\n"
            f"- {long_ago} — 60 min — old entry\n"
        ),
        child_key,
    )
    report = await generate_weekly_report(
        child_id, child_key, wiki_store, gemini=None, today=_TODAY
    )
    summary = report.payload["week_summary"]
    assert summary["session_count"] == 1
    assert summary["total_minutes"] == 25


# ---------------------------------------------------------------------------
# malformed Gemini payload triggers fallback (no week_summary key)


async def test_malformed_gemini_payload_falls_back(
    child_id: uuid.UUID,
    child_key: bytes,
    wiki_store: WikiStore,
    transport: _PayloadMockTransport,
    gemini: GeminiClient,
) -> None:
    _seed_wiki_pages(wiki_store, child_id, child_key)
    transport.payload = {"random": "garbage"}  # missing 'week_summary'
    report = await generate_weekly_report(
        child_id, child_key, wiki_store, gemini=gemini, today=_TODAY
    )
    assert report.payload["week_summary"]["headline"].startswith("Quiet week")
