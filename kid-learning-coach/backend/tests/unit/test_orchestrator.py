"""Unit tests for :mod:`services.orchestrator` (DA-5).

Uses :class:`MockGeminiTransport` swapped in via ``get_transport`` and an
in-memory SQLite-backed ``AsyncSession``.
"""

from __future__ import annotations

import os
import sys
import types
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from models.db_models import Base, ChildSession
from services import gemini_client as gc
from services import orchestrator
from services.context_loader import WIKI_PAGES, seed_wiki_if_missing
from services.ephemeral_store import get_ephemeral_store
from services.gemini_client import ClassifyResult, MockGeminiTransport

# ---------------------------------------------------------------------------
# Test transports


class _SubjectAwareMockTransport(MockGeminiTransport):
    """Distinguishes safety vs subject classify by inspecting the prompt."""

    def __init__(self) -> None:
        super().__init__()
        self.subject_label: str = "chitchat"

    async def classify(
        self, model: str, text: str, classify_prompt: str
    ) -> ClassifyResult:
        self.call_count_classify += 1
        self._maybe_fail()
        if "Classify the subject" in classify_prompt:
            return ClassifyResult(label=self.subject_label, confidence=0.9)
        return ClassifyResult(label="safe", confidence=0.95)


# ---------------------------------------------------------------------------
# Fixtures


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> _SubjectAwareMockTransport:
    fake = _SubjectAwareMockTransport()
    monkeypatch.setattr(gc, "get_transport", lambda: fake)
    monkeypatch.setattr(orchestrator, "get_transport", lambda: fake)
    gc._reset_client_for_tests()
    yield fake
    gc._reset_client_for_tests()


@pytest.fixture(autouse=True)
def _reset_orchestrator_state() -> Any:
    orchestrator._reset_for_tests()
    yield
    orchestrator._reset_for_tests()


@pytest.fixture
def child_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture
def child_key() -> bytes:
    return os.urandom(32)


@pytest.fixture
def cs_id() -> str:
    return str(uuid.uuid4())


@pytest_asyncio.fixture
async def db_child_session(
    session: AsyncSession, child_id: uuid.UUID, cs_id: str
) -> ChildSession:
    """Insert a ``child_sessions`` row matching ``(child_id, cs_id)``."""
    from models.db_models import Child, Parent

    parent = Parent(
        email_hash="x" * 64,
        kdf_salt=b"\x00" * 16,
        wrapped_master_key=b"WMK",
        wrapped_master_key_nonce=b"\x00" * 12,
    )
    session.add(parent)
    await session.flush()
    child = Child(
        id=child_id,
        parent_id=parent.id,
        wrapped_child_key_mk=b"WCK",
        wrapped_child_key_mk_nonce=b"\x00" * 12,
        link_token_nonce="x" * 64,
    )
    session.add(child)
    await session.flush()
    cs = ChildSession(
        id=uuid.UUID(cs_id),
        child_id=child_id,
        jwt_jti="jti-test",
        ends_at=datetime.now(UTC) + timedelta(minutes=30),
    )
    session.add(cs)
    await session.commit()
    return cs


@pytest.fixture
def emit_capture() -> tuple[list[dict[str, Any]], Any]:
    captured: list[dict[str, Any]] = []

    async def emit(frame: dict[str, Any]) -> None:
        captured.append(frame)

    return captured, emit


# ---------------------------------------------------------------------------
# on_session_start


async def test_on_session_start_seeds_wiki_when_missing(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
) -> None:
    config_dir = Path(__file__).resolve().parent.parent.parent / "config"
    ctx = await orchestrator.on_session_start(
        child_id=child_id,
        child_session_id=cs_id,
        ends_at=datetime.now(UTC) + timedelta(minutes=30),
        child_key=child_key,
        db=session,
        data_dir=tmp_path,
        templates_dir=config_dir / "wiki_templates",
    )
    wiki_dir = tmp_path / str(child_id) / "wiki"
    for page in WIKI_PAGES:
        assert (wiki_dir / f"{page}.enc").exists()
    store = get_ephemeral_store()
    assert store.get(cs_id, "profile.md") is not None
    assert ctx.is_first_session is True
    assert ctx.onboarding_done is False


async def test_on_session_start_with_existing_wiki_loads_only(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
) -> None:
    config_dir = Path(__file__).resolve().parent.parent.parent / "config"
    seed_wiki_if_missing(child_id, child_key, tmp_path, config_dir / "wiki_templates")
    # Mark a prior session as ended so first-session check returns False
    prior = ChildSession(
        child_id=child_id,
        jwt_jti="prior-jti",
        ends_at=datetime.now(UTC) - timedelta(minutes=1),
        ended_at=datetime.now(UTC) - timedelta(seconds=30),
        end_reason="time_up",
    )
    session.add(prior)
    await session.commit()
    ctx = await orchestrator.on_session_start(
        child_id=child_id,
        child_session_id=cs_id,
        ends_at=datetime.now(UTC) + timedelta(minutes=30),
        child_key=child_key,
        db=session,
        data_dir=tmp_path,
        templates_dir=config_dir / "wiki_templates",
    )
    assert ctx.is_first_session is False
    assert ctx.onboarding_done is True


# ---------------------------------------------------------------------------
# on_user_message — safe path


async def _start_session(
    session: AsyncSession, tmp_path: Path, child_id: uuid.UUID, cs_id: str, child_key: bytes
) -> orchestrator.SessionContext:
    config_dir = Path(__file__).resolve().parent.parent.parent / "config"
    return await orchestrator.on_session_start(
        child_id=child_id,
        child_session_id=cs_id,
        ends_at=datetime.now(UTC) + timedelta(minutes=30),
        child_key=child_key,
        db=session,
        data_dir=tmp_path,
        templates_dir=config_dir / "wiki_templates",
    )


async def test_on_user_message_safe_path_emits_token_then_done(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
    emit_capture: tuple[list[dict[str, Any]], Any],
) -> None:
    captured, emit = emit_capture
    await _start_session(session, tmp_path, child_id, cs_id, child_key)
    transport.canned_response = "Hello kiddo, what shall we explore?"
    transport.subject_label = "chitchat"
    await orchestrator.on_user_message(cs_id, "what is up", emit, session)
    types_emitted = [f["type"] for f in captured]
    assert "token" in types_emitted
    assert types_emitted[-1] == "done"
    assert transport.call_count_stream == 1


async def test_on_user_message_unsafe_pre_filter_skips_gemini(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
    emit_capture: tuple[list[dict[str, Any]], Any],
) -> None:
    captured, emit = emit_capture
    await _start_session(session, tmp_path, child_id, cs_id, child_key)
    await orchestrator.on_user_message(
        cs_id, "my email is kid@example.com please reply", emit, session
    )
    assert transport.call_count_stream == 0
    types_emitted = [f["type"] for f in captured]
    assert types_emitted == ["token", "done"]
    assert "private" in captured[0]["text"].lower() or "personal" in captured[0]["text"].lower()


async def test_three_math_messages_switches_to_homework_helper(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
    emit_capture: tuple[list[dict[str, Any]], Any],
) -> None:
    _, emit = emit_capture
    ctx = await _start_session(session, tmp_path, child_id, cs_id, child_key)
    transport.subject_label = "math"
    transport.canned_response = "Hmm, what could we try?"
    for question in ("what is 2 plus 2", "what is 10 times 5", "explain fractions"):
        await orchestrator.on_user_message(cs_id, question, emit, session)
    assert ctx.agent_state.current_agent == "homework_helper"
    assert ctx.agent_state.subject_history[-3:] == ["math", "math", "math"]


async def test_unsafe_input_does_not_advance_subject_history(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
    emit_capture: tuple[list[dict[str, Any]], Any],
) -> None:
    _, emit = emit_capture
    ctx = await _start_session(session, tmp_path, child_id, cs_id, child_key)
    await orchestrator.on_user_message(
        cs_id, "call me at 555-123-4567", emit, session
    )
    assert ctx.agent_state.subject_history == []


async def test_on_user_image_forces_homework_helper(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
    emit_capture: tuple[list[dict[str, Any]], Any],
) -> None:
    captured, emit = emit_capture
    ctx = await _start_session(session, tmp_path, child_id, cs_id, child_key)
    transport.canned_response = "OK let's read this together"
    await orchestrator.on_user_image(
        cs_id, image_id="img-abc", caption="my homework", emit=emit, db=session
    )
    assert ctx.agent_state.current_agent == "homework_helper"
    types_emitted = [f["type"] for f in captured]
    assert "token" in types_emitted
    assert types_emitted[-1] == "done"


# ---------------------------------------------------------------------------
# Onboarding


async def test_onboarding_step_1_writes_nickname_to_profile(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
    emit_capture: tuple[list[dict[str, Any]], Any],
) -> None:
    captured, emit = emit_capture
    await _start_session(session, tmp_path, child_id, cs_id, child_key)
    await orchestrator.on_onboarding_answer(cs_id, 1, "Sparky", emit, session)
    profile = get_ephemeral_store().get(cs_id, "profile.md")
    assert isinstance(profile, str)
    assert "Sparky" in profile
    assert captured[-1]["type"] == "onboarding_step"
    assert captured[-1]["step"] == 2


async def test_onboarding_completes_after_5_answers(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
    emit_capture: tuple[list[dict[str, Any]], Any],
) -> None:
    captured, emit = emit_capture
    ctx = await _start_session(session, tmp_path, child_id, cs_id, child_key)
    answers = ["Sparky", "3", "space", "math", "yes"]
    for step, answer in enumerate(answers, start=1):
        await orchestrator.on_onboarding_answer(cs_id, step, answer, emit, session)
    assert ctx.onboarding_done is True
    assert captured[-1]["type"] == "onboarding_done"


# ---------------------------------------------------------------------------
# on_session_end


async def test_on_session_end_persists_changes_purges_store_updates_db(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
    emit_capture: tuple[list[dict[str, Any]], Any],
) -> None:
    _, emit = emit_capture
    await _start_session(session, tmp_path, child_id, cs_id, child_key)
    await orchestrator.on_onboarding_answer(cs_id, 1, "Sparky", emit, session)

    await orchestrator.on_session_end(
        cs_id, "client_close", session, data_dir=tmp_path
    )
    # store purged
    assert get_ephemeral_store().get(cs_id, "profile.md") is None
    assert orchestrator.get_session(cs_id) is None
    # db row updated
    await session.refresh(db_child_session)
    assert db_child_session.ended_at is not None
    assert db_child_session.end_reason == "client_close"


async def test_on_session_end_compile_lazy_import_skips_when_missing(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
    emit_capture: tuple[list[dict[str, Any]], Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, emit = emit_capture
    monkeypatch.delitem(sys.modules, "services.wiki_compiler", raising=False)
    await _start_session(session, tmp_path, child_id, cs_id, child_key)
    await orchestrator.on_onboarding_answer(cs_id, 1, "Sparky", emit, session)
    await orchestrator.on_session_end(cs_id, "time_up", session, data_dir=tmp_path)
    # changed page should still be persisted on disk (encrypted)
    enc = tmp_path / str(child_id) / "wiki" / "profile.md.enc"
    assert enc.exists()


async def test_on_session_end_with_compile_runs_when_module_present(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
    emit_capture: tuple[list[dict[str, Any]], Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[tuple[uuid.UUID, str, str, bytes | None]] = []

    async def fake_compile_session(
        cid: uuid.UUID,
        csid: str,
        transcript: str,
        ck: bytes,
        store: Any,
        wiki_store: Any,
        gemini: Any = None,
        changed_pages_out: set[str] | None = None,
    ) -> Any:
        captured.append((cid, csid, transcript, ck))
        from models.wiki_models import WikiCompileResult

        return WikiCompileResult()

    fake_wiki_store = types.ModuleType("services.wiki_store")

    class _StubWikiStore:
        def __init__(self, data_dir: Path) -> None:
            self.data_dir = data_dir

    fake_wiki_store.WikiStore = _StubWikiStore  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "services.wiki_store", fake_wiki_store)

    fake_module = types.ModuleType("services.wiki_compiler")
    fake_module.compile_session = fake_compile_session  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "services.wiki_compiler", fake_module)

    _, emit = emit_capture
    await _start_session(session, tmp_path, child_id, cs_id, child_key)
    await orchestrator.on_onboarding_answer(cs_id, 1, "Sparky", emit, session)
    await orchestrator.on_session_end(cs_id, "time_up", session, data_dir=tmp_path)
    assert len(captured) == 1
    assert captured[0][0] == child_id
    assert captured[0][1] == cs_id


# ---------------------------------------------------------------------------
# Time-up enforcement during a turn


async def test_time_up_during_message_emits_session_end(
    tmp_path: Path,
    session: AsyncSession,
    child_id: uuid.UUID,
    cs_id: str,
    child_key: bytes,
    db_child_session: ChildSession,
    transport: _SubjectAwareMockTransport,
    emit_capture: tuple[list[dict[str, Any]], Any],
) -> None:
    captured, emit = emit_capture
    ctx = await _start_session(session, tmp_path, child_id, cs_id, child_key)
    ctx.ends_at = datetime.now(UTC) - timedelta(seconds=1)
    await orchestrator.on_user_message(cs_id, "hi", emit, session)
    types_emitted = [f["type"] for f in captured]
    assert "session_end" in types_emitted
    assert orchestrator.get_session(cs_id) is None
