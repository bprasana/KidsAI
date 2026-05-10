"""Unit tests for ``services.wiki_compiler`` (DA-7)."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import pytest

from models.wiki_models import WikiCompileResult
from services.context_cache import ContextCache
from services.context_loader import (
    WIKI_PAGES,
    load_wiki_to_store,
    seed_wiki_if_missing,
)
from services.ephemeral_store import EphemeralStore
from services.gemini_client import (
    GeminiClient,
    MockGeminiTransport,
    StructuredResult,
)
from services.token_tracker import TokenTracker
from services.wiki_compiler import (
    WikiCompileError,
    apply_compile_result_to_store,
    compile_session,
)
from services.wiki_store import WikiStore

# ---------------------------------------------------------------------------
# Test transport with configurable structured payloads


class _PayloadMockTransport(MockGeminiTransport):
    """Mock transport that returns pre-staged structured payloads."""

    def __init__(self) -> None:
        super().__init__()
        self.payloads: list[Any] = []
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
        if not self.payloads:
            return await super().structured_output(
                model, contents, system_instruction, response_schema, cache_id
            )
        payload = self.payloads.pop(0)
        if not isinstance(payload, dict):
            payload = {"value": payload}
        return StructuredResult(
            data=payload, input_tokens=10, output_tokens=20, cached_tokens=0
        )


# ---------------------------------------------------------------------------
# Fixtures


@pytest.fixture
def child_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture
def session_id() -> str:
    return f"sess-{uuid.uuid4()}"


@pytest.fixture
def child_key() -> bytes:
    return os.urandom(32)


@pytest.fixture
def store() -> EphemeralStore:
    return EphemeralStore()


@pytest.fixture
def wiki_store(tmp_path: Path) -> WikiStore:
    return WikiStore(tmp_path)


@pytest.fixture
def transport() -> _PayloadMockTransport:
    return _PayloadMockTransport()


@pytest.fixture
def gemini(
    transport: _PayloadMockTransport, tmp_path: Path
) -> GeminiClient:
    tracker = TokenTracker(jsonl_path=tmp_path / "tokens.jsonl")
    return GeminiClient(transport=transport, cache=ContextCache(), tracker=tracker)


@pytest.fixture
def seeded_session(
    store: EphemeralStore, session_id: str
) -> EphemeralStore:
    """Pre-populate the ephemeral store with template-shaped wiki pages."""
    config_dir = Path(__file__).resolve().parent.parent.parent / "config"
    templates_dir = config_dir / "wiki_templates"
    for page in WIKI_PAGES:
        path = templates_dir / page
        if path.exists():
            store.put(session_id, page, path.read_text(encoding="utf-8"))
    return store


_HAPPY_PAYLOAD: dict[str, Any] = {
    "profile_updates": {
        "nickname": "Sparky",
        "grade_band": "3-5",
        "preferred_examples": ["space"],
    },
    "learning_state_updates": [
        {
            "topic": "fractions",
            "mastery": "developing",
            "evidence": "got 3/4 right",
        }
    ],
    "new_strengths": ["asks great clarifying questions"],
    "new_interests": ["volcanoes"],
    "struggle_updates": [{"topic": "long division", "detail": "regrouping"}],
    "session_summary": "Worked on fractions, then dove into volcanoes.",
    "parent_alerts": [],
    "curiosity_questions": ["Why is lava red?"],
}

_INVALID_PAYLOAD: dict[str, Any] = {
    "learning_state_updates": [
        {"topic": "x", "mastery": "WIZARD", "evidence": "y"}
    ]
}


# ---------------------------------------------------------------------------
# happy path


async def test_happy_path_returns_result_mutates_store_marks_compiled(
    child_id: uuid.UUID,
    session_id: str,
    child_key: bytes,
    seeded_session: EphemeralStore,
    wiki_store: WikiStore,
    transport: _PayloadMockTransport,
    gemini: GeminiClient,
) -> None:
    transport.payloads = [_HAPPY_PAYLOAD]
    changed: set[str] = set()
    result = await compile_session(
        child_id,
        session_id,
        "[12:00:00] kid: tell me about fractions\n[12:00:01] buddy: sure!",
        child_key,
        seeded_session,
        wiki_store,
        gemini=gemini,
        changed_pages_out=changed,
    )
    assert isinstance(result, WikiCompileResult)
    assert result.session_summary.startswith("Worked")
    assert "profile.md" in changed
    assert "interests.md" in changed
    assert "learning-state.md" in changed
    assert "strengths.md" in changed
    assert "session-log.md" in changed
    assert "index.md" in changed

    profile_md = seeded_session.get(session_id, "profile.md")
    assert isinstance(profile_md, str)
    assert "Sparky" in profile_md

    interests_md = seeded_session.get(session_id, "interests.md")
    assert isinstance(interests_md, str)
    assert "volcanoes" in interests_md

    state_md = seeded_session.get(session_id, "learning-state.md")
    assert isinstance(state_md, str)
    assert "fractions" in state_md
    assert "developing" in state_md

    log_md = seeded_session.get(session_id, "session-log.md")
    assert isinstance(log_md, str)
    assert "Worked on fractions" in log_md

    assert wiki_store.is_compiled(child_id, session_id)
    assert transport.compile_calls == 1


# ---------------------------------------------------------------------------
# idempotence


async def test_second_call_with_same_session_id_skips_gemini(
    child_id: uuid.UUID,
    session_id: str,
    child_key: bytes,
    seeded_session: EphemeralStore,
    wiki_store: WikiStore,
    transport: _PayloadMockTransport,
    gemini: GeminiClient,
) -> None:
    transport.payloads = [_HAPPY_PAYLOAD]
    await compile_session(
        child_id,
        session_id,
        "kid: hi",
        child_key,
        seeded_session,
        wiki_store,
        gemini=gemini,
    )
    assert transport.compile_calls == 1
    second = await compile_session(
        child_id,
        session_id,
        "kid: hi again",
        child_key,
        seeded_session,
        wiki_store,
        gemini=gemini,
    )
    assert transport.compile_calls == 1  # not called again
    assert second.session_summary == ""
    assert second.learning_state_updates == []


# ---------------------------------------------------------------------------
# empty transcript


async def test_empty_transcript_skips_gemini_but_marks_compiled(
    child_id: uuid.UUID,
    session_id: str,
    child_key: bytes,
    seeded_session: EphemeralStore,
    wiki_store: WikiStore,
    transport: _PayloadMockTransport,
    gemini: GeminiClient,
) -> None:
    result = await compile_session(
        child_id,
        session_id,
        "   \n  ",
        child_key,
        seeded_session,
        wiki_store,
        gemini=gemini,
    )
    assert transport.compile_calls == 0
    assert wiki_store.is_compiled(child_id, session_id)
    assert result == WikiCompileResult()


# ---------------------------------------------------------------------------
# malformed → retry succeeds


async def test_first_attempt_invalid_then_retry_recovers(
    child_id: uuid.UUID,
    session_id: str,
    child_key: bytes,
    seeded_session: EphemeralStore,
    wiki_store: WikiStore,
    transport: _PayloadMockTransport,
    gemini: GeminiClient,
) -> None:
    transport.payloads = [_INVALID_PAYLOAD, _HAPPY_PAYLOAD]
    result = await compile_session(
        child_id,
        session_id,
        "kid: hi",
        child_key,
        seeded_session,
        wiki_store,
        gemini=gemini,
    )
    assert transport.compile_calls == 2
    assert result.session_summary.startswith("Worked")
    assert wiki_store.is_compiled(child_id, session_id)
    assert not wiki_store.transcript_exists(child_id, session_id)


# ---------------------------------------------------------------------------
# malformed twice → store raw transcript + raise


async def test_two_malformed_responses_stores_raw_and_raises(
    child_id: uuid.UUID,
    session_id: str,
    child_key: bytes,
    seeded_session: EphemeralStore,
    wiki_store: WikiStore,
    transport: _PayloadMockTransport,
    gemini: GeminiClient,
) -> None:
    transport.payloads = [_INVALID_PAYLOAD, _INVALID_PAYLOAD]
    transcript = "[12:00:00] kid: tell me about fractions"
    with pytest.raises(WikiCompileError):
        await compile_session(
            child_id,
            session_id,
            transcript,
            child_key,
            seeded_session,
            wiki_store,
            gemini=gemini,
        )
    assert transport.compile_calls == 2
    assert wiki_store.transcript_exists(child_id, session_id)
    # Transcript was encrypted — content not on disk in plaintext.
    raw_path = wiki_store.page_path(child_id, "stub")  # any path under data
    blob_dir = raw_path.parent.parent / "raw" / "transcripts"
    blob = (blob_dir / f"{session_id}.enc").read_bytes()
    assert transcript.encode("utf-8") not in blob
    # Wiki not corrupted — no compile marker
    assert not wiki_store.is_compiled(child_id, session_id)


# ---------------------------------------------------------------------------
# apply_compile_result_to_store unit tests


def test_apply_profile_updates_replaces_field_line(
    seeded_session: EphemeralStore, session_id: str
) -> None:
    result = WikiCompileResult.model_validate(
        {"profile_updates": {"nickname": "Zippy"}}
    )
    changed: set[str] = set()
    apply_compile_result_to_store(session_id, result, seeded_session, changed)
    assert "profile.md" in changed
    profile = seeded_session.get(session_id, "profile.md")
    assert isinstance(profile, str)
    assert "- **Nickname**: Zippy" in profile


def test_apply_new_interests_appends_dated_bullet(
    seeded_session: EphemeralStore, session_id: str
) -> None:
    result = WikiCompileResult.model_validate({"new_interests": ["dinosaurs"]})
    changed: set[str] = set()
    apply_compile_result_to_store(session_id, result, seeded_session, changed)
    assert "interests.md" in changed
    interests = seeded_session.get(session_id, "interests.md")
    assert isinstance(interests, str)
    assert "dinosaurs" in interests
    assert "first mentioned" in interests


def test_apply_learning_state_upserts_and_first_replaces_placeholder(
    seeded_session: EphemeralStore, session_id: str
) -> None:
    result = WikiCompileResult.model_validate(
        {
            "learning_state_updates": [
                {
                    "topic": "fractions",
                    "mastery": "learning",
                    "evidence": "halves vs quarters",
                }
            ]
        }
    )
    changed: set[str] = set()
    apply_compile_result_to_store(session_id, result, seeded_session, changed)
    assert "learning-state.md" in changed
    state = seeded_session.get(session_id, "learning-state.md")
    assert isinstance(state, str)
    assert "fractions" in state
    assert "learning" in state
    assert "(empty until first session)" not in state

    # Second pass with same topic, different mastery → upsert (replace, not append)
    result2 = WikiCompileResult.model_validate(
        {
            "learning_state_updates": [
                {
                    "topic": "fractions",
                    "mastery": "developing",
                    "evidence": "now getting 4/4",
                }
            ]
        }
    )
    apply_compile_result_to_store(session_id, result2, seeded_session, set())
    state2 = seeded_session.get(session_id, "learning-state.md")
    assert isinstance(state2, str)
    assert state2.count("- fractions —") == 1
    assert "developing" in state2


def test_apply_index_refresh_inserts_recent_summary(
    seeded_session: EphemeralStore, session_id: str
) -> None:
    result = WikiCompileResult.model_validate(
        {"session_summary": "Talked about volcanoes."}
    )
    changed: set[str] = set()
    apply_compile_result_to_store(session_id, result, seeded_session, changed)
    assert "index.md" in changed
    index = seeded_session.get(session_id, "index.md")
    assert isinstance(index, str)
    assert "## Recent summaries" in index
    assert "Talked about volcanoes." in index
    assert "(none yet" not in index


def test_apply_session_log_prepends_dated_entry(
    seeded_session: EphemeralStore, session_id: str
) -> None:
    result = WikiCompileResult.model_validate(
        {"session_summary": "First session — talked about space."}
    )
    apply_compile_result_to_session_log(seeded_session, session_id, result)
    log_md = seeded_session.get(session_id, "session-log.md")
    assert isinstance(log_md, str)
    assert "talked about space" in log_md
    # Now add a second session — the new entry should appear above the first
    result2 = WikiCompileResult.model_validate(
        {"session_summary": "Second session — read a story."}
    )
    apply_compile_result_to_session_log(seeded_session, session_id, result2)
    log_md2 = seeded_session.get(session_id, "session-log.md")
    assert isinstance(log_md2, str)
    second_idx = log_md2.find("read a story")
    first_idx = log_md2.find("talked about space")
    assert second_idx != -1 and first_idx != -1
    assert second_idx < first_idx


def apply_compile_result_to_session_log(
    store: EphemeralStore, sid: str, result: WikiCompileResult
) -> None:
    """Tiny test helper that scopes apply to just session-log.md."""
    apply_compile_result_to_store(sid, result, store, set())


# ---------------------------------------------------------------------------
# end-to-end orchestrator-style flow


async def test_end_to_end_seed_load_compile_writes_persistable_pages(
    tmp_path: Path,
    child_id: uuid.UUID,
    session_id: str,
    child_key: bytes,
    transport: _PayloadMockTransport,
    gemini: GeminiClient,
) -> None:
    """Mimics what DA-5 does: seed templates → load to store → compile."""
    config_dir = Path(__file__).resolve().parent.parent.parent / "config"
    templates_dir = config_dir / "wiki_templates"
    seed_wiki_if_missing(child_id, child_key, tmp_path, templates_dir)

    store = EphemeralStore()
    load_wiki_to_store(child_id, session_id, child_key, tmp_path, store)
    wiki_store = WikiStore(tmp_path)

    transport.payloads = [_HAPPY_PAYLOAD]
    changed: set[str] = set()
    await compile_session(
        child_id,
        session_id,
        "[12:00:00] kid: hi\n[12:00:05] buddy: hello!",
        child_key,
        store,
        wiki_store,
        gemini=gemini,
        changed_pages_out=changed,
    )
    # Verify in-memory pages were updated as expected.
    profile = store.get(session_id, "profile.md")
    interests = store.get(session_id, "interests.md")
    state = store.get(session_id, "learning-state.md")
    assert isinstance(profile, str) and "Sparky" in profile
    assert isinstance(interests, str) and "volcanoes" in interests
    assert isinstance(state, str) and "fractions" in state
    assert wiki_store.is_compiled(child_id, session_id)
