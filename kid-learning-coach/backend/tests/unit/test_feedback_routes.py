"""Unit tests for :mod:`routes.feedback_routes` (Phase 9.1)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from main import app
from models.db_models import (
    Base,
    Child,
    ChildSession,
    KidFeedback,
    Parent,
    ParentSession,
)
from utils.db import get_db
from utils.jwt_helpers import issue_child_jwt, issue_parent_jwt


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[Any]:
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def client(engine: Any) -> AsyncIterator[TestClient]:
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with Session() as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def kid_setup(engine: Any) -> AsyncIterator[dict[str, Any]]:
    """Seed parent + child + active child_session, return a kid JWT."""
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    parent_id = uuid.uuid4()
    child_id = uuid.uuid4()
    cs_id = uuid.uuid4()
    other_parent_id = uuid.uuid4()
    other_child_id = uuid.uuid4()
    async with Session() as db:
        parent = Parent(
            id=parent_id,
            email_hash="a" * 64,
            kdf_salt=b"\x00" * 16,
            wrapped_master_key=b"WMK",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        other_parent = Parent(
            id=other_parent_id,
            email_hash="b" * 64,
            kdf_salt=b"\x00" * 16,
            wrapped_master_key=b"WMK",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add_all([parent, other_parent])
        await db.flush()
        child = Child(
            id=child_id,
            parent_id=parent.id,
            wrapped_child_key_mk=b"x",
            wrapped_child_key_mk_nonce=b"\x00" * 12,
            link_token_nonce="x" * 64,
            session_minutes=30,
        )
        other_child = Child(
            id=other_child_id,
            parent_id=other_parent.id,
            wrapped_child_key_mk=b"x",
            wrapped_child_key_mk_nonce=b"\x00" * 12,
            link_token_nonce="o" * 64,
            session_minutes=30,
        )
        db.add_all([child, other_child])
        jti = uuid.uuid4().hex
        cs = ChildSession(
            id=cs_id,
            child_id=child_id,
            jwt_jti=jti,
            ends_at=datetime.now(UTC) + timedelta(minutes=30),
        )
        db.add(cs)
        await db.commit()
        token, _ = issue_child_jwt(
            str(child_id), str(cs_id), jti=jti, ttl_minutes=30
        )
    yield {
        "parent_id": str(parent_id),
        "other_parent_id": str(other_parent_id),
        "child_id": str(child_id),
        "other_child_id": str(other_child_id),
        "child_session_id": str(cs_id),
        "kid_jwt": token,
    }


@pytest_asyncio.fixture
async def parent_jwt(engine: Any, kid_setup: dict[str, Any]) -> AsyncIterator[str]:
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    jti = uuid.uuid4().hex
    async with Session() as db:
        ps = ParentSession(
            parent_id=uuid.UUID(kid_setup["parent_id"]),
            jwt_jti=jti,
            expires_at=datetime.now(UTC) + timedelta(hours=12),
        )
        db.add(ps)
        await db.commit()
    token, _ = issue_parent_jwt(kid_setup["parent_id"], jti=jti, ttl_hours=12)
    yield token


@pytest_asyncio.fixture
async def other_parent_jwt(
    engine: Any, kid_setup: dict[str, Any]
) -> AsyncIterator[str]:
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    jti = uuid.uuid4().hex
    async with Session() as db:
        ps = ParentSession(
            parent_id=uuid.UUID(kid_setup["other_parent_id"]),
            jwt_jti=jti,
            expires_at=datetime.now(UTC) + timedelta(hours=12),
        )
        db.add(ps)
        await db.commit()
    token, _ = issue_parent_jwt(
        kid_setup["other_parent_id"], jti=jti, ttl_hours=12
    )
    yield token


def _kh(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# POST /api/chat/feedback


def test_post_feedback_start_mood(
    client: TestClient, kid_setup: dict[str, Any]
) -> None:
    res = client.post(
        "/api/chat/feedback",
        json={"kind": "start_mood", "payload": {"mood": "happy"}},
        headers=_kh(kid_setup["kid_jwt"]),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["accepted"] is True
    assert body["deduplicated"] is False
    assert body["feedback_id"]


def test_post_feedback_turn_reaction(
    client: TestClient, kid_setup: dict[str, Any]
) -> None:
    res = client.post(
        "/api/chat/feedback",
        json={
            "kind": "turn_reaction",
            "payload": {"turn_id": "abc-1", "reaction": "thumbs_up"},
        },
        headers=_kh(kid_setup["kid_jwt"]),
    )
    assert res.status_code == 200
    assert res.json()["accepted"] is True


def test_post_feedback_end_reflection(
    client: TestClient, kid_setup: dict[str, Any]
) -> None:
    res = client.post(
        "/api/chat/feedback",
        json={"kind": "end_reflection", "payload": {"rating": 5, "note": "fun"}},
        headers=_kh(kid_setup["kid_jwt"]),
    )
    assert res.status_code == 200


def test_post_feedback_rejects_invalid_kind(
    client: TestClient, kid_setup: dict[str, Any]
) -> None:
    res = client.post(
        "/api/chat/feedback",
        json={"kind": "bogus", "payload": {}},
        headers=_kh(kid_setup["kid_jwt"]),
    )
    # FastAPI's Literal validation returns 422 — both 400 and 422 indicate
    # the payload was rejected; we accept either.
    assert res.status_code in (400, 422)


def test_post_feedback_rejects_missing_mood(
    client: TestClient, kid_setup: dict[str, Any]
) -> None:
    res = client.post(
        "/api/chat/feedback",
        json={"kind": "start_mood", "payload": {}},
        headers=_kh(kid_setup["kid_jwt"]),
    )
    assert res.status_code == 400


def test_post_feedback_rejects_bad_rating(
    client: TestClient, kid_setup: dict[str, Any]
) -> None:
    res = client.post(
        "/api/chat/feedback",
        json={"kind": "end_reflection", "payload": {"rating": 99}},
        headers=_kh(kid_setup["kid_jwt"]),
    )
    assert res.status_code == 400


def test_post_feedback_turn_reaction_idempotent(
    client: TestClient, kid_setup: dict[str, Any], engine: Any
) -> None:
    body = {
        "kind": "turn_reaction",
        "payload": {"turn_id": "abc-2", "reaction": "thumbs_up"},
    }
    first = client.post(
        "/api/chat/feedback", json=body, headers=_kh(kid_setup["kid_jwt"])
    )
    second = client.post(
        "/api/chat/feedback", json=body, headers=_kh(kid_setup["kid_jwt"])
    )
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["deduplicated"] is False
    assert second.json()["deduplicated"] is True
    assert first.json()["feedback_id"] == second.json()["feedback_id"]

    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def _count_rows() -> int:
        async with Session() as db:
            res = await db.execute(
                select(KidFeedback).where(KidFeedback.kind == "turn_reaction")
            )
            return len(res.scalars().all())

    import asyncio

    rows = asyncio.get_event_loop().run_until_complete(_count_rows())
    assert rows == 1


def test_post_feedback_requires_kid_jwt(client: TestClient) -> None:
    res = client.post(
        "/api/chat/feedback",
        json={"kind": "start_mood", "payload": {"mood": "happy"}},
    )
    assert res.status_code in (401, 422)


# ---------------------------------------------------------------------------
# GET /api/dashboard/feedback


def test_get_dashboard_feedback_owns_child(
    client: TestClient, kid_setup: dict[str, Any], parent_jwt: str
) -> None:
    # First seed a feedback row by posting as the kid.
    client.post(
        "/api/chat/feedback",
        json={"kind": "start_mood", "payload": {"mood": "happy"}},
        headers=_kh(kid_setup["kid_jwt"]),
    )
    res = client.get(
        f"/api/dashboard/feedback?child_id={kid_setup['child_id']}&window_days=7",
        headers=_kh(parent_jwt),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["child_id"] == kid_setup["child_id"]
    assert body["total_feedback_rows"] == 1
    assert body["start_mood_counts"] == {"happy": 1}


def test_get_dashboard_feedback_rejects_other_parents_child(
    client: TestClient, kid_setup: dict[str, Any], other_parent_jwt: str
) -> None:
    """Parent A must NOT be able to read feedback for parent B's child."""
    res = client.get(
        f"/api/dashboard/feedback?child_id={kid_setup['child_id']}&window_days=7",
        headers=_kh(other_parent_jwt),
    )
    assert res.status_code == 404
    assert res.json()["detail"] == "child_not_found"


def test_get_dashboard_feedback_requires_parent_jwt(
    client: TestClient, kid_setup: dict[str, Any]
) -> None:
    res = client.get(
        f"/api/dashboard/feedback?child_id={kid_setup['child_id']}&window_days=7"
    )
    assert res.status_code in (401, 422)


def test_get_dashboard_feedback_invalid_child_id(
    client: TestClient, parent_jwt: str
) -> None:
    res = client.get(
        "/api/dashboard/feedback?child_id=not-a-uuid&window_days=7",
        headers=_kh(parent_jwt),
    )
    assert res.status_code == 404
