"""Unit tests for the dev-only routes (``/dev/last-otp`` + ``/dev/fast-forward``).

These routes are only mounted when ``ENV=test``. We validate:

1. ``/dev/last-otp`` round-trips through :class:`LocalCaptureProvider`.
2. ``/dev/fast-forward`` mutates ``ChildSession.ends_at`` in the DB and
   returns the new ``ends_at`` timestamp.
3. Both endpoints 404 cleanly on missing records.
4. Both endpoints 404 when ``ENV`` is not test (defence in depth).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from models.db_models import Base, Child, ChildSession, Parent
from routes.dev_routes import router as dev_router
from services import email_service
from utils.config import get_settings
from utils.db import get_db


def _build_app() -> FastAPI:
    """Build a minimal FastAPI app that mounts only the dev router.

    We skip ``main:app`` so this test file is independent from the rest of
    the route mounting; that keeps the test fast and avoids accidental
    coverage drift if other routers fail to import.
    """
    app = FastAPI()
    app.include_router(dev_router)
    return app


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[Any]:
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def client(engine: Any) -> AsyncIterator[TestClient]:
    app = _build_app()
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with Session() as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db

    # Force test environment + reset the email provider singleton so we get a
    # fresh LocalCaptureProvider for each test.
    settings = get_settings()
    original_env = settings.env
    settings.env = "test"
    email_service.reset_email_provider()

    with TestClient(app) as c:
        yield c

    settings.env = original_env
    email_service.reset_email_provider()
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# /dev/last-otp


def test_last_otp_404_when_no_capture(client: TestClient) -> None:
    res = client.get("/dev/last-otp", params={"email": "nobody@example.com"})
    assert res.status_code == 404


def test_last_otp_returns_captured_code(client: TestClient) -> None:
    provider = email_service.get_email_provider()
    # LocalCaptureProvider exposes send_otp synchronously enough for tests
    # via asyncio.run-style call.
    import asyncio

    asyncio.get_event_loop().run_until_complete(
        provider.send_otp(
            to_email="alice@example.com",
            code="123456",
            purpose="login",
            ttl_minutes=5,
        )
    )
    res = client.get("/dev/last-otp", params={"email": "alice@example.com"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["code"] == "123456"
    assert body["purpose"] == "login"


def test_last_otp_404_when_env_is_not_test(client: TestClient) -> None:
    settings = get_settings()
    settings.env = "dev"
    try:
        res = client.get(
            "/dev/last-otp", params={"email": "alice@example.com"}
        )
        assert res.status_code == 404
    finally:
        settings.env = "test"


# ---------------------------------------------------------------------------
# /dev/fast-forward


async def _seed_session(engine: Any) -> tuple[uuid.UUID, datetime]:
    """Insert a parent + child + child_session, return (session_id, ends_at)."""
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with Session() as db:
        parent = Parent(
            email_hash="p" * 64,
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
            link_token_nonce=os.urandom(8).hex(),
        )
        db.add(child)
        await db.flush()
        ends = datetime.now(UTC) + timedelta(minutes=30)
        sess = ChildSession(
            child_id=child.id,
            jwt_jti=uuid.uuid4().hex,
            ends_at=ends,
        )
        db.add(sess)
        await db.commit()
        return sess.id, ends


def test_fast_forward_moves_ends_at(client: TestClient, engine: Any) -> None:
    import asyncio

    sess_id, original_ends = asyncio.get_event_loop().run_until_complete(
        _seed_session(engine)
    )
    res = client.post(
        "/dev/fast-forward",
        json={"child_session_id": str(sess_id), "seconds_until_end": 30},
    )
    assert res.status_code == 200, res.text
    new_ends = datetime.fromisoformat(res.json()["ends_at"])
    if new_ends.tzinfo is None:
        new_ends = new_ends.replace(tzinfo=UTC)
    expected = datetime.now(UTC) + timedelta(seconds=30)
    delta = abs((new_ends - expected).total_seconds())
    assert delta < 5, f"new ends_at out of bounds: {new_ends} vs {expected}"
    assert new_ends < original_ends


def test_fast_forward_negative_moves_to_past(
    client: TestClient, engine: Any
) -> None:
    import asyncio

    sess_id, _ = asyncio.get_event_loop().run_until_complete(_seed_session(engine))
    res = client.post(
        "/dev/fast-forward",
        json={"child_session_id": str(sess_id), "seconds_until_end": -10},
    )
    assert res.status_code == 200
    new_ends = datetime.fromisoformat(res.json()["ends_at"])
    if new_ends.tzinfo is None:
        new_ends = new_ends.replace(tzinfo=UTC)
    assert new_ends < datetime.now(UTC)


def test_fast_forward_404_for_unknown_session(client: TestClient) -> None:
    res = client.post(
        "/dev/fast-forward",
        json={
            "child_session_id": str(uuid.uuid4()),
            "seconds_until_end": 30,
        },
    )
    assert res.status_code == 404


def test_fast_forward_400_on_invalid_uuid(client: TestClient) -> None:
    res = client.post(
        "/dev/fast-forward",
        json={"child_session_id": "not-a-uuid", "seconds_until_end": 30},
    )
    assert res.status_code == 400


def test_fast_forward_404_when_env_is_not_test(
    client: TestClient, engine: Any
) -> None:
    import asyncio

    sess_id, _ = asyncio.get_event_loop().run_until_complete(_seed_session(engine))
    settings = get_settings()
    settings.env = "dev"
    try:
        res = client.post(
            "/dev/fast-forward",
            json={
                "child_session_id": str(sess_id),
                "seconds_until_end": 30,
            },
        )
        assert res.status_code == 404
    finally:
        settings.env = "test"
