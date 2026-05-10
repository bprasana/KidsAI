"""Unit tests for :mod:`services.metrics_service` (Phase 9.1).

Uses an in-memory SQLite engine via the same patterns as existing tests.
The ``_JSONType`` decorator collapses to a regular ``JSON`` column on
SQLite, so all aggregation that relies on Python-side filtering of
nested JSON (e.g. mood/reaction counts) is covered here.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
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

from models.db_models import (
    AuditLogEntry,
    Base,
    Child,
    ChildSession,
    KidFeedback,
    OtpChallenge,
    Parent,
)
from services import metrics_service as ms
from services.metrics_service import (
    EventTypes,
    compute_admin_metrics,
    compute_parent_feedback_summary,
    record_event,
)
from utils.config import get_settings
from utils.logger import hash_id


@pytest_asyncio.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    yield Session
    await engine.dispose()


@pytest.fixture
def isolated_token_log(tmp_path: Path) -> Iterator[Path]:
    """Point ``tokens.jsonl`` at a tmp dir so other tests' writes don't leak in."""
    settings = get_settings()
    original = settings.audit_log_dir
    settings.audit_log_dir = str(tmp_path)
    yield tmp_path / "tokens.jsonl"
    settings.audit_log_dir = original


def _seed_token_lines(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


# ---------------------------------------------------------------------------
# record_event


@pytest.mark.asyncio
async def test_record_event_persists_with_hashed_ids(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    parent_id = str(uuid.uuid4())
    child_id = str(uuid.uuid4())
    cs_id = str(uuid.uuid4())
    async with session_factory() as db:
        row = await record_event(
            db,
            EventTypes.CHILD_SESSION_STARTED,
            "child",
            parent_id=parent_id,
            child_id=child_id,
            child_session_id=cs_id,
            value={"some": "metric", "purpose": "smoke"},
        )
        await db.commit()
        assert row.parent_id_hash == hash_id(parent_id)
        assert row.child_id_hash == hash_id(child_id)
        assert row.child_session_id_hash == hash_id(cs_id)
        assert row.value_json == {"some": "metric", "purpose": "smoke"}
        assert row.event_type == "child_session_started"
        assert row.actor_type == "child"
        # Critical PII guard: raw IDs MUST NEVER appear in the row.
        for raw in (parent_id, child_id, cs_id):
            assert raw not in (row.parent_id_hash or "")
            assert raw not in (row.child_id_hash or "")
            assert raw not in (row.child_session_id_hash or "")
            assert raw not in json.dumps(row.value_json)


@pytest.mark.asyncio
async def test_record_event_accepts_uuid_objects(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    pid = uuid.uuid4()
    async with session_factory() as db:
        row = await record_event(
            db,
            EventTypes.OTP_SENT,
            "parent",
            parent_id=pid,
            value={"purpose": "login"},
        )
        await db.commit()
        assert row.parent_id_hash == hash_id(str(pid))


# ---------------------------------------------------------------------------
# compute_admin_metrics — empty + minimal cases


@pytest.mark.asyncio
async def test_compute_admin_metrics_empty_window(
    session_factory: async_sessionmaker[AsyncSession],
    isolated_token_log: Path,
) -> None:
    async with session_factory() as db:
        metrics = await compute_admin_metrics(db, window_days=7)
    assert metrics.dau == 0
    assert metrics.wau == 0
    assert metrics.sessions_total == 0
    assert metrics.avg_session_minutes is None
    assert metrics.gemini_tokens_in_total == 0
    assert metrics.gemini_estimated_cost_usd == 0.0
    assert metrics.otp_send_count == 0
    assert metrics.new_device_otp_count == 0
    assert metrics.otp_success_rate is None
    assert metrics.error_rate is None
    assert metrics.feedback_sentiment_summary.total_feedback_rows == 0
    # 7 days back + the current day == 8 buckets.
    assert len(metrics.sessions_per_day) == 8
    for bucket in metrics.sessions_per_day:
        assert bucket.count == 0


@pytest.mark.asyncio
async def test_compute_admin_metrics_one_parent_one_session(
    session_factory: async_sessionmaker[AsyncSession],
    isolated_token_log: Path,
) -> None:
    parent_id = str(uuid.uuid4())
    child_id = str(uuid.uuid4())
    cs_id = uuid.uuid4()
    now = datetime.now(UTC)
    async with session_factory() as db:
        parent = Parent(
            email_hash="a" * 64,
            kdf_salt=b"\x00" * 16,
            wrapped_master_key=b"WMK",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        child = Child(
            id=uuid.UUID(child_id),
            parent_id=parent.id,
            wrapped_child_key_mk=b"CK",
            wrapped_child_key_mk_nonce=b"\x00" * 12,
            link_token_nonce="z" * 64,
            session_minutes=30,
        )
        db.add(child)
        cs = ChildSession(
            id=cs_id,
            child_id=child.id,
            jwt_jti=uuid.uuid4().hex,
            started_at=now - timedelta(minutes=20),
            ends_at=now + timedelta(minutes=10),
            ended_at=now - timedelta(minutes=5),
        )
        db.add(cs)
        await record_event(
            db,
            EventTypes.CHILD_SESSION_STARTED,
            "child",
            parent_id=parent_id,
            child_id=child_id,
            child_session_id=str(cs_id),
        )
        await db.commit()
        metrics = await compute_admin_metrics(db, window_days=7)

    assert metrics.dau == 1
    assert metrics.wau == 1
    assert metrics.sessions_total == 1
    assert metrics.avg_session_minutes is not None
    assert 14 <= metrics.avg_session_minutes <= 16


@pytest.mark.asyncio
async def test_compute_admin_metrics_multi_day_buckets(
    session_factory: async_sessionmaker[AsyncSession],
    isolated_token_log: Path,
) -> None:
    now = datetime.now(UTC)
    parent_uuid = uuid.uuid4()
    child_uuid = uuid.uuid4()
    async with session_factory() as db:
        parent = Parent(
            id=parent_uuid,
            email_hash="b" * 64,
            kdf_salt=b"\x00" * 16,
            wrapped_master_key=b"x",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        child = Child(
            id=child_uuid,
            parent_id=parent.id,
            wrapped_child_key_mk=b"x",
            wrapped_child_key_mk_nonce=b"\x00" * 12,
            link_token_nonce="m" * 64,
            session_minutes=30,
        )
        db.add(child)
        await db.flush()
        for offset_days in (0, 0, 1, 3):
            db.add(
                ChildSession(
                    id=uuid.uuid4(),
                    child_id=child_uuid,
                    jwt_jti=uuid.uuid4().hex,
                    started_at=now - timedelta(days=offset_days),
                    ends_at=now - timedelta(days=offset_days) + timedelta(minutes=30),
                    ended_at=now - timedelta(days=offset_days) + timedelta(minutes=20),
                )
            )
        await db.commit()
        metrics = await compute_admin_metrics(db, window_days=7)

    assert metrics.sessions_total == 4
    by_date = {b.date.isoformat(): b.count for b in metrics.sessions_per_day}
    today = now.date().isoformat()
    yesterday = (now - timedelta(days=1)).date().isoformat()
    three_ago = (now - timedelta(days=3)).date().isoformat()
    assert by_date[today] == 2
    assert by_date[yesterday] == 1
    assert by_date[three_ago] == 1


@pytest.mark.asyncio
async def test_token_spend_aggregation_and_cost_estimation(
    session_factory: async_sessionmaker[AsyncSession],
    isolated_token_log: Path,
) -> None:
    now = datetime.now(UTC)
    rows = [
        {
            "model": "gemini-2.5-flash",
            "input_tokens": 1_000_000,
            "output_tokens": 500_000,
            "cached_tokens": 0,
            "latency_ms": 100,
            "child_session_hash": None,
            "agent_type": None,
            "timestamp": now.isoformat(),
            "call_kind": "chat_stream",
        },
        {
            "model": "gemini-2.5-pro",
            "input_tokens": 200_000,
            "output_tokens": 100_000,
            "cached_tokens": 0,
            "latency_ms": 100,
            "child_session_hash": None,
            "agent_type": None,
            "timestamp": now.isoformat(),
            "call_kind": "compile",
        },
        # Outside the window — must be ignored.
        {
            "model": "gemini-2.5-flash",
            "input_tokens": 99_999_999,
            "output_tokens": 99_999_999,
            "cached_tokens": 0,
            "latency_ms": 100,
            "child_session_hash": None,
            "agent_type": None,
            "timestamp": (now - timedelta(days=14)).isoformat(),
            "call_kind": "chat_stream",
        },
    ]
    _seed_token_lines(isolated_token_log, rows)
    async with session_factory() as db:
        metrics = await compute_admin_metrics(db, window_days=7)
    assert metrics.gemini_tokens_in_total == 1_000_000 + 200_000
    assert metrics.gemini_tokens_out_total == 500_000 + 100_000
    by_kind = {b.call_kind: b for b in metrics.gemini_tokens_by_call_kind}
    assert by_kind["chat_stream"].input_tokens == 1_000_000
    assert by_kind["compile"].calls == 1
    expected_cost = (
        1.0 * 0.075 + 0.5 * 0.30 + 0.2 * 1.25 + 0.1 * 5.00
    )
    assert metrics.gemini_estimated_cost_usd == pytest.approx(expected_cost, abs=1e-4)


@pytest.mark.asyncio
async def test_otp_success_rate_and_send_counts(
    session_factory: async_sessionmaker[AsyncSession],
    isolated_token_log: Path,
) -> None:
    now = datetime.now(UTC)
    async with session_factory() as db:
        parent = Parent(
            email_hash="c" * 64,
            kdf_salt=b"\x00" * 16,
            wrapped_master_key=b"x",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        # 4 issued: 2 login (1 consumed), 2 new_device (1 consumed)
        for purpose, consumed in (
            ("login", True),
            ("login", False),
            ("new_device", True),
            ("new_device", False),
        ):
            db.add(
                OtpChallenge(
                    parent_id=parent.id,
                    purpose=purpose,
                    code_hash="0" * 64,
                    created_at=now - timedelta(minutes=30),
                    expires_at=now + timedelta(minutes=5),
                    consumed_at=now if consumed else None,
                )
            )
        # An older row outside the window — must NOT influence rate.
        db.add(
            OtpChallenge(
                parent_id=parent.id,
                purpose="login",
                code_hash="1" * 64,
                created_at=now - timedelta(days=30),
                expires_at=now - timedelta(days=29),
                consumed_at=None,
            )
        )
        await db.commit()
        metrics = await compute_admin_metrics(db, window_days=7)
    assert metrics.otp_send_count == 4
    assert metrics.new_device_otp_count == 2
    assert metrics.otp_success_rate == pytest.approx(2 / 4)


@pytest.mark.asyncio
async def test_error_rate_from_audit_log(
    session_factory: async_sessionmaker[AsyncSession],
    isolated_token_log: Path,
) -> None:
    now = datetime.now(UTC)
    async with session_factory() as db:
        for event in (
            "otp_sent",
            "otp_verify_success",
            "otp_verify_fail",
            "new_device_otp_send_failed",
            "kill_switch",
        ):
            db.add(
                AuditLogEntry(
                    actor_type="parent",
                    actor_hash="h" * 64,
                    event=event,
                    metadata_json={"k": "v"},
                    ts=now - timedelta(minutes=5),
                )
            )
        await db.commit()
        metrics = await compute_admin_metrics(db, window_days=7)
    assert metrics.audit_event_count == 5
    # otp_verify_fail (ends in _fail) + new_device_otp_send_failed (ends in _failed)
    assert metrics.error_event_count == 2
    assert metrics.error_rate == pytest.approx(2 / 5)


@pytest.mark.asyncio
async def test_feedback_sentiment_summary(
    session_factory: async_sessionmaker[AsyncSession],
    isolated_token_log: Path,
) -> None:
    now = datetime.now(UTC)
    parent_uuid = uuid.uuid4()
    child_uuid = uuid.uuid4()
    cs_id = uuid.uuid4()
    async with session_factory() as db:
        parent = Parent(
            id=parent_uuid,
            email_hash="d" * 64,
            kdf_salt=b"\x00" * 16,
            wrapped_master_key=b"x",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        child = Child(
            id=child_uuid,
            parent_id=parent.id,
            wrapped_child_key_mk=b"x",
            wrapped_child_key_mk_nonce=b"\x00" * 12,
            link_token_nonce="n" * 64,
            session_minutes=30,
        )
        db.add(child)
        cs = ChildSession(
            id=cs_id,
            child_id=child_uuid,
            jwt_jti=uuid.uuid4().hex,
            started_at=now,
            ends_at=now + timedelta(minutes=30),
        )
        db.add(cs)
        await db.flush()
        # 2 happy + 1 tired moods, 2 thumbs_up + 1 confused, 2 ratings (4, 2)
        for mood in ("happy", "happy", "tired"):
            db.add(
                KidFeedback(
                    child_session_id=cs_id,
                    child_id=child_uuid,
                    kind="start_mood",
                    payload_json={"mood": mood},
                )
            )
        for reaction in ("thumbs_up", "thumbs_up", "confused"):
            db.add(
                KidFeedback(
                    child_session_id=cs_id,
                    child_id=child_uuid,
                    kind="turn_reaction",
                    payload_json={"turn_id": uuid.uuid4().hex, "reaction": reaction},
                )
            )
        for rating in (4, 2):
            db.add(
                KidFeedback(
                    child_session_id=cs_id,
                    child_id=child_uuid,
                    kind="end_reflection",
                    payload_json={"rating": rating},
                )
            )
        await db.commit()
        metrics = await compute_admin_metrics(db, window_days=7)

    summary = metrics.feedback_sentiment_summary
    assert summary.start_mood_counts == {"happy": 2, "tired": 1}
    assert summary.turn_reaction_counts == {"thumbs_up": 2, "confused": 1}
    assert summary.end_reflection_avg_rating == pytest.approx(3.0)
    assert summary.end_reflection_count == 2
    assert summary.total_feedback_rows == 8


# ---------------------------------------------------------------------------
# compute_parent_feedback_summary


@pytest.mark.asyncio
async def test_parent_feedback_summary_scoped_to_child(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    parent_uuid = uuid.uuid4()
    child_a_uuid = uuid.uuid4()
    child_b_uuid = uuid.uuid4()
    cs_a_uuid = uuid.uuid4()
    cs_b_uuid = uuid.uuid4()
    async with session_factory() as db:
        parent = Parent(
            id=parent_uuid,
            email_hash="e" * 64,
            kdf_salt=b"\x00" * 16,
            wrapped_master_key=b"x",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        child_a = Child(
            id=child_a_uuid,
            parent_id=parent.id,
            wrapped_child_key_mk=b"x",
            wrapped_child_key_mk_nonce=b"\x00" * 12,
            link_token_nonce="a" * 64,
            session_minutes=30,
        )
        child_b = Child(
            id=child_b_uuid,
            parent_id=parent.id,
            wrapped_child_key_mk=b"x",
            wrapped_child_key_mk_nonce=b"\x00" * 12,
            link_token_nonce="b" * 64,
            session_minutes=30,
        )
        db.add_all([child_a, child_b])
        await db.flush()
        cs_a = ChildSession(
            id=cs_a_uuid,
            child_id=child_a_uuid,
            jwt_jti=uuid.uuid4().hex,
            started_at=now,
            ends_at=now + timedelta(minutes=30),
        )
        cs_b = ChildSession(
            id=cs_b_uuid,
            child_id=child_b_uuid,
            jwt_jti=uuid.uuid4().hex,
            started_at=now,
            ends_at=now + timedelta(minutes=30),
        )
        db.add_all([cs_a, cs_b])
        await db.flush()
        db.add(
            KidFeedback(
                child_session_id=cs_a_uuid,
                child_id=child_a_uuid,
                kind="start_mood",
                payload_json={"mood": "happy"},
            )
        )
        db.add(
            KidFeedback(
                child_session_id=cs_b_uuid,
                child_id=child_b_uuid,
                kind="start_mood",
                payload_json={"mood": "tired"},
            )
        )
        await db.commit()
        summary = await compute_parent_feedback_summary(
            db, str(parent.id), str(child_a_uuid), window_days=30
        )
    assert summary.total_feedback_rows == 1
    assert summary.start_mood_counts == {"happy": 1}
    assert "tired" not in summary.start_mood_counts


# ---------------------------------------------------------------------------
# Constants module exports — ensure the sibling agent contract holds.


def test_event_types_constants_present() -> None:
    """Sibling agent calls record_event with these strings — keep them stable."""
    assert EventTypes.CHILD_SESSION_STARTED == "child_session_started"
    assert EventTypes.SESSION_EXTENDED == "session_extended"
    assert EventTypes.OTP_SENT == "otp_sent"
    assert EventTypes.OTP_VERIFY_SUCCESS == "otp_verify_success"
    assert EventTypes.OTP_VERIFY_FAIL == "otp_verify_fail"
    assert EventTypes.KID_FEEDBACK_RECORDED == "kid_feedback_recorded"


def test_module_exports_callback_registrar() -> None:
    """Boot-time helper must remain importable from main.py."""
    assert callable(ms.ensure_session_metrics_callback_registered)
