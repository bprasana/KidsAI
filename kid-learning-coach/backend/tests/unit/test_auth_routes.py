"""Smoke tests for the FastAPI auth router using ``TestClient``.

We override the ``get_db`` dependency to inject an in-memory SQLite-backed
``AsyncSession``. The DA-4 modules are stubbed only when they get exercised
(grant issue) so this file can run with or without DA-4 present.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from main import app
from models.db_models import Base
from services.email_service import reset_email_provider
from utils.db import get_db


@pytest_asyncio.fixture
async def _engine() -> AsyncIterator[Any]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def client(_engine: Any) -> AsyncIterator[TestClient]:
    Session = async_sessionmaker(_engine, expire_on_commit=False, class_=AsyncSession)

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with Session() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    reset_email_provider()
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    reset_email_provider()


def _signup_payload(email: str = "alice@example.com") -> dict[str, Any]:
    import base64
    return {
        "email": email,
        "wrapped_master_key": base64.b64encode(b"WRAPPED_MK_DUMMY").decode(),
        "wrapped_master_key_nonce": base64.b64encode(b"\x00" * 12).decode(),
        "salt": base64.b64encode(b"\x01" * 16).decode(),
        "kdf_iterations": 600_000,
    }


def test_signup_creates_parent(client: TestClient) -> None:
    res = client.post("/api/auth/signup", json=_signup_payload())
    assert res.status_code == 200, res.text
    body = res.json()
    assert "parent_id" in body and body["created"] is True


def test_request_otp_returns_ttl(client: TestClient) -> None:
    client.post("/api/auth/signup", json=_signup_payload())
    res = client.post(
        "/api/auth/request-otp",
        json={"email": "alice@example.com", "purpose": "login"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["expires_in_seconds"] == 5 * 60


def test_request_otp_unknown_email_returns_404(client: TestClient) -> None:
    res = client.post(
        "/api/auth/request-otp",
        json={"email": "nobody@example.com", "purpose": "login"},
    )
    assert res.status_code == 404
    assert "detail" in res.json()


def test_verify_otp_invalid_returns_401(client: TestClient) -> None:
    client.post("/api/auth/signup", json=_signup_payload())
    client.post(
        "/api/auth/request-otp",
        json={"email": "alice@example.com", "purpose": "login"},
    )
    res = client.post(
        "/api/auth/verify-otp",
        json={"email": "alice@example.com", "code": "000000", "purpose": "login"},
    )
    assert res.status_code == 401


def test_verify_otp_happy_path(client: TestClient) -> None:
    client.post("/api/auth/signup", json=_signup_payload())
    client.post(
        "/api/auth/request-otp",
        json={"email": "alice@example.com", "purpose": "login"},
    )
    from services.email_service import get_email_provider

    captured = get_email_provider().get_last_capture("alice@example.com")
    assert captured is not None
    res = client.post(
        "/api/auth/verify-otp",
        json={
            "email": "alice@example.com",
            "code": captured.code,
            "purpose": "login",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert "jwt" in body
    assert "alice@example.com" not in body["jwt"]
    assert isinstance(body["children"], list)


def test_kill_session_requires_auth(client: TestClient) -> None:
    res = client.post("/api/auth/kill-session", json={"child_session_id": "00000000-0000-0000-0000-000000000000"})
    assert res.status_code in (401, 422)  # 422 if header missing entirely


def test_grants_list_requires_auth(client: TestClient) -> None:
    res = client.get("/api/auth/grants")
    assert res.status_code in (401, 422)


def test_session_status_requires_token(client: TestClient) -> None:
    res = client.get("/api/auth/session-status")
    assert res.status_code in (401, 422)


def test_child_session_unknown_link_returns_404(client: TestClient) -> None:
    res = client.post(
        "/api/auth/child-session",
        json={
            "link_nonce": "missing-link",
            "fingerprint": {
                "user_agent": "UA",
                "screen": "x",
                "tz": "UTC",
                "lang": "en",
            },
        },
    )
    assert res.status_code == 404


def test_kill_session_with_valid_jwt(client: TestClient) -> None:
    client.post("/api/auth/signup", json=_signup_payload())
    client.post(
        "/api/auth/request-otp",
        json={"email": "alice@example.com", "purpose": "login"},
    )
    from services.email_service import get_email_provider

    captured = get_email_provider().get_last_capture("alice@example.com")
    assert captured is not None
    verify = client.post(
        "/api/auth/verify-otp",
        json={
            "email": "alice@example.com",
            "code": captured.code,
            "purpose": "login",
        },
    )
    token = verify.json()["jwt"]
    # Killing a non-existent session should return 404 (auth passes through).
    res = client.post(
        "/api/auth/kill-session",
        headers={"Authorization": f"Bearer {token}"},
        json={"child_session_id": "00000000-0000-0000-0000-000000000000"},
    )
    assert res.status_code == 404
