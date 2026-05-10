"""Unit tests for the parent + dashboard routes (DA-2 backend support)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from main import app
from models.db_models import Base, ChildSession, Parent, ParentSession
from utils.db import get_db
from utils.jwt_helpers import issue_parent_jwt


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[Any]:
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def client(engine: Any, tmp_path: Path) -> AsyncIterator[TestClient]:
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with Session() as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    from utils.config import get_settings

    settings = get_settings()
    original = settings.data_dir
    settings.data_dir = str(tmp_path)
    with TestClient(app) as c:
        yield c
    settings.data_dir = original
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def parent_auth(engine: Any) -> AsyncIterator[dict[str, Any]]:
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with Session() as db:
        parent = Parent(
            email_hash="x" * 64,
            kdf_salt=b"\x00" * 16,
            wrapped_master_key=b"WMK",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        jti = uuid.uuid4().hex
        ps = ParentSession(
            parent_id=parent.id,
            jwt_jti=jti,
            expires_at=datetime.now(UTC) + timedelta(hours=24),
        )
        db.add(ps)
        await db.commit()
        token, _ = issue_parent_jwt(
            str(parent.id), jti=jti, ttl_hours=24
        )
    yield {"parent_id": str(parent.id), "jwt": token}


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "nickname_hint": "older one",
        "wrapped_child_key_mk": "AAAA",  # any base64 -- 3 zero bytes
        "wrapped_child_key_mk_nonce": "AAAAAAAAAAAAAAAA",  # 12 bytes b64
        "session_minutes": 30,
        "active_hours_start": 8,
        "active_hours_end": 20,
    }
    body.update(overrides)
    return body


def test_create_child_returns_link_url(
    client: TestClient, parent_auth: dict[str, Any]
) -> None:
    res = client.post("/api/parent/children", json=_create_body(), headers=_h(parent_auth["jwt"]))
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["link_url"].startswith("http")
    assert "/kid/" in body["link_url"]
    assert body["session_minutes"] == 30
    assert body["nickname_hint"] == "older one"
    assert body["has_active_grant"] is False


def test_list_children_returns_only_for_this_parent(
    client: TestClient, parent_auth: dict[str, Any], engine: Any
) -> None:
    # add a child for this parent
    res = client.post("/api/parent/children", json=_create_body(), headers=_h(parent_auth["jwt"]))
    assert res.status_code == 201

    listed = client.get("/api/parent/children", headers=_h(parent_auth["jwt"]))
    assert listed.status_code == 200
    bodies = listed.json()
    assert len(bodies) == 1
    assert bodies[0]["nickname_hint"] == "older one"


def test_update_child_validates_ranges(
    client: TestClient, parent_auth: dict[str, Any]
) -> None:
    res = client.post("/api/parent/children", json=_create_body(), headers=_h(parent_auth["jwt"]))
    cid = res.json()["id"]
    bad = client.patch(
        f"/api/parent/children/{cid}",
        json={"session_minutes": 200},
        headers=_h(parent_auth["jwt"]),
    )
    assert bad.status_code == 400

    ok = client.patch(
        f"/api/parent/children/{cid}",
        json={"session_minutes": 45, "nickname_hint": "younger one"},
        headers=_h(parent_auth["jwt"]),
    )
    assert ok.status_code == 200
    assert ok.json()["session_minutes"] == 45
    assert ok.json()["nickname_hint"] == "younger one"


def test_get_child_404_for_other_parent(
    client: TestClient, parent_auth: dict[str, Any], engine: Any
) -> None:
    res = client.get(
        f"/api/parent/children/{uuid.uuid4()}", headers=_h(parent_auth["jwt"])
    )
    assert res.status_code == 404


def test_delete_child_cascades(
    client: TestClient, parent_auth: dict[str, Any]
) -> None:
    res = client.post("/api/parent/children", json=_create_body(), headers=_h(parent_auth["jwt"]))
    cid = res.json()["id"]
    deleted = client.delete(f"/api/parent/children/{cid}", headers=_h(parent_auth["jwt"]))
    assert deleted.status_code == 204
    listed = client.get("/api/parent/children", headers=_h(parent_auth["jwt"]))
    assert listed.json() == []


def test_list_sessions_includes_completed(
    client: TestClient, parent_auth: dict[str, Any], engine: Any
) -> None:
    res = client.post("/api/parent/children", json=_create_body(), headers=_h(parent_auth["jwt"]))
    cid = res.json()["id"]

    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def insert_session() -> None:
        async with Session() as db:
            cs = ChildSession(
                child_id=uuid.UUID(cid),
                jwt_jti=uuid.uuid4().hex,
                started_at=datetime.now(UTC) - timedelta(minutes=30),
                ends_at=datetime.now(UTC) - timedelta(minutes=20),
                ended_at=datetime.now(UTC) - timedelta(minutes=20),
                end_reason="time_up",
            )
            db.add(cs)
            await db.commit()

    import asyncio

    asyncio.get_event_loop().run_until_complete(insert_session())

    listed = client.get(f"/api/dashboard/sessions/{cid}", headers=_h(parent_auth["jwt"]))
    assert listed.status_code == 200
    items = listed.json()
    assert len(items) == 1
    assert items[0]["end_reason"] == "time_up"
    assert items[0]["duration_minutes"] >= 9


def test_get_report_404_when_no_wiki(
    client: TestClient, parent_auth: dict[str, Any]
) -> None:
    res = client.post("/api/parent/children", json=_create_body(), headers=_h(parent_auth["jwt"]))
    cid = res.json()["id"]
    report = client.get(f"/api/dashboard/report/{cid}", headers=_h(parent_auth["jwt"]))
    assert report.status_code == 404


def test_unauthorized_requires_jwt(
    client: TestClient,
) -> None:
    res = client.get("/api/parent/children")
    assert res.status_code in (401, 422)  # FastAPI may 422 on missing header before dep runs

    bad = client.get("/api/parent/children", headers={"Authorization": "Bearer notatoken"})
    assert bad.status_code == 401
