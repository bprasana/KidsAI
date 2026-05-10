"""Unit tests for :mod:`routes.chat_routes` (DA-5).

Uses ``fastapi.testclient.TestClient`` (which supports ``websocket_connect``).
The DB is in-memory SQLite via the ``get_db`` override; the gemini transport
is mock-swapped via ``services.gemini_client.get_transport``.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from main import app
from models.db_models import Base, Child, ChildSession, KidAccessGrant, Parent
from services import gemini_client as gc
from services import orchestrator
from services.gemini_client import ClassifyResult, MockGeminiTransport
from services.image_store import MAX_BYTES
from utils.db import get_db
from utils.jwt_helpers import issue_child_jwt

JPEG_HEAD = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01"
PNG_HEAD = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


class _SubjectAwareMockTransport(MockGeminiTransport):
    def __init__(self) -> None:
        super().__init__()
        self.subject_label: str = "chitchat"

    async def classify(
        self, model: str, text: str, classify_prompt: str
    ) -> ClassifyResult:
        self.call_count_classify += 1
        if "Classify the subject" in classify_prompt:
            return ClassifyResult(label=self.subject_label, confidence=0.9)
        return ClassifyResult(label="safe", confidence=0.95)


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[Any]:
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest.fixture(autouse=True)
def _reset_singletons() -> Iterator[None]:
    orchestrator._reset_for_tests()
    gc._reset_client_for_tests()
    yield
    orchestrator._reset_for_tests()
    gc._reset_client_for_tests()


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> _SubjectAwareMockTransport:
    fake = _SubjectAwareMockTransport()
    monkeypatch.setattr(gc, "get_transport", lambda: fake)
    monkeypatch.setattr(orchestrator, "get_transport", lambda: fake)
    return fake


@pytest_asyncio.fixture
async def client(
    engine: Any, transport: _SubjectAwareMockTransport, tmp_path: Path
) -> AsyncIterator[TestClient]:
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with Session() as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    # redirect orchestrator data dir to tmp_path so we don't pollute repo
    from utils.config import get_settings

    settings = get_settings()
    original_data = settings.data_dir
    settings.data_dir = str(tmp_path)
    with TestClient(app) as c:
        yield c
    settings.data_dir = original_data
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# DB helpers


@pytest_asyncio.fixture
async def setup_session(
    engine: Any, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    """Create parent+child+grant+child_session, return JWT and key info."""
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    plaintext_ck = os.urandom(32)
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
        await db.flush()
        grant = KidAccessGrant(
            child_id=child.id,
            wrapped_child_key_kek=b"\x00" * 16,
            wrapped_child_key_kek_nonce=b"\x00" * 12,
            kek_version=1,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        db.add(grant)
        cs_id = uuid.uuid4()
        ends_at = datetime.now(UTC) + timedelta(minutes=30)
        cs = ChildSession(
            id=cs_id,
            child_id=child.id,
            jwt_jti=uuid.uuid4().hex,
            ends_at=ends_at,
        )
        db.add(cs)
        await db.commit()
        token, _ = issue_child_jwt(
            str(child.id), str(cs_id), jti=cs.jwt_jti, ttl_minutes=30
        )

    async def fake_open_grant(cid: uuid.UUID, _db: AsyncSession) -> bytes:
        return plaintext_ck

    monkeypatch.setattr(orchestrator, "_open_active_grant_ck", fake_open_grant)

    yield {
        "child_id": child.id,
        "child_session_id": str(cs_id),
        "jwt": token,
        "child_key": plaintext_ck,
    }


# ---------------------------------------------------------------------------
# Image upload


def test_upload_image_rejects_oversized(
    client: TestClient, setup_session: dict[str, Any]
) -> None:
    big = JPEG_HEAD + b"\x00" * (MAX_BYTES + 1)
    res = client.post(
        "/api/chat/upload-image",
        headers={"Authorization": f"Bearer {setup_session['jwt']}"},
        files={"file": ("homework.jpg", big, "image/jpeg")},
    )
    assert res.status_code == 400


def test_upload_image_rejects_wrong_magic(
    client: TestClient, setup_session: dict[str, Any]
) -> None:
    bogus = b"GIF89a" + b"\x00" * 200
    res = client.post(
        "/api/chat/upload-image",
        headers={"Authorization": f"Bearer {setup_session['jwt']}"},
        files={"file": ("notes.gif", bogus, "image/gif")},
    )
    assert res.status_code == 400


def test_upload_image_accepts_valid_jpeg(
    client: TestClient, setup_session: dict[str, Any]
) -> None:
    payload = JPEG_HEAD + os.urandom(2048)
    res = client.post(
        "/api/chat/upload-image",
        headers={"Authorization": f"Bearer {setup_session['jwt']}"},
        files={"file": ("homework.jpg", payload, "image/jpeg")},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["kind"] == "image/jpeg"
    assert body["image_id"]


def test_upload_image_requires_jwt(client: TestClient) -> None:
    res = client.post(
        "/api/chat/upload-image",
        files={"file": ("x.jpg", JPEG_HEAD + b"x", "image/jpeg")},
    )
    assert res.status_code in (401, 422)


# ---------------------------------------------------------------------------
# WebSocket auth + handshake


def test_ws_invalid_jwt_closes_4401(client: TestClient) -> None:
    with pytest.raises(Exception):
        with client.websocket_connect(
            "/api/chat/ws", subprotocols=["bearer.not.a.valid.jwt"]
        ):
            pass


def test_ws_no_subprotocol_closes_4401(client: TestClient) -> None:
    with pytest.raises(Exception):
        with client.websocket_connect("/api/chat/ws") as ws:
            ws.receive_text()


def test_ws_valid_jwt_emits_first_onboarding_step(
    client: TestClient, setup_session: dict[str, Any]
) -> None:
    sub = f"bearer.{setup_session['jwt']}"
    with client.websocket_connect("/api/chat/ws", subprotocols=[sub]) as ws:
        first = json.loads(ws.receive_text())
        assert first["type"] == "onboarding_step"
        assert first["step"] == 1
        assert first["total"] == 5


def test_ws_message_round_trip_emits_token_done(
    client: TestClient,
    setup_session: dict[str, Any],
    transport: _SubjectAwareMockTransport,
) -> None:
    transport.canned_response = "Hi friend!"
    sub = f"bearer.{setup_session['jwt']}"
    with client.websocket_connect("/api/chat/ws", subprotocols=[sub]) as ws:
        # consume onboarding step first
        first = json.loads(ws.receive_text())
        assert first["type"] == "onboarding_step"
        ws.send_text(json.dumps({"type": "user_message", "content": "hello"}))
        types_seen: list[str] = []
        for _ in range(20):
            frame = json.loads(ws.receive_text())
            types_seen.append(frame["type"])
            if frame["type"] == "done":
                break
        assert "token" in types_seen
        assert types_seen[-1] == "done"


def test_ws_after_time_up_closes(
    client: TestClient,
    setup_session: dict[str, Any],
    engine: Any,
) -> None:
    """If the session has already ended, the WS handshake closes immediately."""
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def expire() -> None:
        async with Session() as db:
            cs = await db.get(ChildSession, uuid.UUID(setup_session["child_session_id"]))
            assert cs is not None
            cs.ended_at = datetime.now(UTC)
            cs.end_reason = "time_up"
            await db.commit()

    import asyncio

    asyncio.get_event_loop().run_until_complete(expire())
    sub = f"bearer.{setup_session['jwt']}"
    with pytest.raises(Exception):
        with client.websocket_connect("/api/chat/ws", subprotocols=[sub]) as ws:
            ws.receive_text()
