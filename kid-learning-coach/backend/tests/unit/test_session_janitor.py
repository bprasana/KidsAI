"""Phase 9.1 — services.session_janitor unit tests.

Covers:

- ``sweep_once`` flips an expired (``ends_at <= now``, ``ended_at IS NULL``)
  row to ``ended_at`` + ``end_reason='time_up'`` even when no live
  orchestrator ctx exists for it.
- ``sweep_once`` returns ``{expired, warned, scanned}`` counts.
- The 5-minute warning is fired exactly once per session ctx (idempotent
  via ``ctx.warned_5min``) and pushes a ``time_warning`` LiveFrame to the
  bus.
- An already-ended row is left alone (no double end_reason).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from models.db_models import Base, Child, ChildSession, Parent
from services import orchestrator, session_janitor
from services.agent_router import AgentState
from services.conversation_manager import ConversationManager
from services.live_session_bus import get_live_bus


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[Any]:
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def patched_db(engine: Any, monkeypatch: Any) -> AsyncIterator[Any]:
    """Point ``utils.db.SessionLocal`` at the in-memory engine for the
    duration of the test so :func:`sweep_once` reads from the same DB."""
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    import utils.db as udb

    monkeypatch.setattr(udb, "SessionLocal", Session)
    monkeypatch.setattr(session_janitor, "SessionLocal", Session)
    yield Session


async def _seed_parent_child(Session: Any) -> uuid.UUID:
    async with Session() as db:
        parent = Parent(
            email_hash="x" * 64,
            kdf_salt=b"\x00" * 16,
            wrapped_master_key=b"WMK",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        child = Child(
            parent_id=parent.id,
            wrapped_child_key_mk=b"WCK",
            wrapped_child_key_mk_nonce=b"\x00" * 12,
            link_token_nonce="x" * 64,
            session_minutes=30,
        )
        db.add(child)
        await db.commit()
        return child.id


async def _insert_session(
    Session: Any, child_id: uuid.UUID, ends_at: datetime
) -> uuid.UUID:
    async with Session() as db:
        cs_id = uuid.uuid4()
        cs = ChildSession(
            id=cs_id,
            child_id=child_id,
            jwt_jti=uuid.uuid4().hex,
            started_at=datetime.now(UTC) - timedelta(minutes=30),
            ends_at=ends_at,
        )
        db.add(cs)
        await db.commit()
        return cs_id


# ---------------------------------------------------------------------------


async def test_sweep_expires_orphan_session(patched_db: Any) -> None:
    Session = patched_db
    child_id = await _seed_parent_child(Session)
    cs_id = await _insert_session(
        Session, child_id, datetime.now(UTC) - timedelta(minutes=5)
    )
    counts = await session_janitor.sweep_once()
    assert counts["expired"] == 1
    assert counts["scanned"] == 1
    async with Session() as db:
        cs = await db.get(ChildSession, cs_id)
        assert cs is not None
        assert cs.ended_at is not None
        assert cs.end_reason == "time_up"


async def test_sweep_skips_active_session(patched_db: Any) -> None:
    Session = patched_db
    child_id = await _seed_parent_child(Session)
    await _insert_session(
        Session, child_id, datetime.now(UTC) + timedelta(minutes=20)
    )
    counts = await session_janitor.sweep_once()
    assert counts["expired"] == 0
    assert counts["warned"] == 0


async def test_sweep_skips_already_ended_session(patched_db: Any) -> None:
    Session = patched_db
    child_id = await _seed_parent_child(Session)
    cs_id = await _insert_session(
        Session, child_id, datetime.now(UTC) - timedelta(hours=1)
    )
    async with Session() as db:
        cs = await db.get(ChildSession, cs_id)
        assert cs is not None
        cs.ended_at = datetime.now(UTC) - timedelta(minutes=30)
        cs.end_reason = "client_close"
        await db.commit()
    counts = await session_janitor.sweep_once()
    assert counts["expired"] == 0
    assert counts["scanned"] == 0


async def test_sweep_emits_5min_warning_to_kid_emit(patched_db: Any) -> None:
    """Warning fires exactly once when ends_at - now lands in the warn window."""
    Session = patched_db
    child_id = await _seed_parent_child(Session)
    # 5 minutes remaining puts us mid-window (270..330)
    cs_id = await _insert_session(
        Session, child_id, datetime.now(UTC) + timedelta(seconds=300)
    )
    captured: list[dict[str, Any]] = []

    async def fake_emit(frame: dict[str, Any]) -> None:
        captured.append(frame)

    orchestrator._reset_for_tests()
    ctx = orchestrator.SessionContext(
        child_id=child_id,
        child_session_id=str(cs_id),
        agent_state=AgentState(),
        conversation=ConversationManager(max_turns=15),
        ends_at=datetime.now(UTC) + timedelta(seconds=300),
        kid_emit=fake_emit,
    )
    orchestrator._SESSIONS[str(cs_id)] = ctx

    counts = await session_janitor.sweep_once()
    assert counts["warned"] == 1
    assert ctx.warned_5min is True
    assert len(captured) == 1
    assert captured[0]["type"] == "time_warning"
    assert captured[0]["minutes_remaining"] in (5, 6)
    assert captured[0]["can_extend"] is True

    # Idempotent — second sweep does not double-fire.
    counts2 = await session_janitor.sweep_once()
    assert counts2["warned"] == 0
    assert len(captured) == 1
    orchestrator._reset_for_tests()


async def test_sweep_warning_publishes_to_bus_even_without_ctx(
    patched_db: Any,
) -> None:
    """When there's no live ctx (kid hasn't connected) we still push to bus."""
    Session = patched_db
    child_id = await _seed_parent_child(Session)
    cs_id = await _insert_session(
        Session, child_id, datetime.now(UTC) + timedelta(seconds=290)
    )
    bus = get_live_bus()
    bus.purge(str(cs_id))
    counts = await session_janitor.sweep_once()
    # warned=0 because ctx is missing, but a frame should hit the bus.
    assert counts["warned"] == 0
    # subscribe and read with a small timeout to confirm we got a warning frame
    import asyncio

    async def collect() -> list[Any]:
        out: list[Any] = []
        gen = bus.subscribe(str(cs_id))
        try:
            frame = await asyncio.wait_for(gen.__anext__(), timeout=0.5)
            out.append(frame)
        except asyncio.TimeoutError:
            pass
        return out

    frames = await collect()
    assert len(frames) >= 1
    assert frames[0].kind == "time_warning"
    bus.purge(str(cs_id))
