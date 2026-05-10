"""Phase 9.2 BE gap B — per-child extension policy overrides.

Pins the override behaviour shipped in
:mod:`config.session_policy` x :mod:`routes.chat_routes`. These are the
direct unit tests for the cap rule:

- ``Child.max_extensions_per_session`` is honoured in preference to the
  global :data:`config.session_policy.MAX_EXTENSIONS_PER_SESSION`.
- ``None`` means "inherit global", so the global cap still applies.
- The error message reflects the *effective* cap so the kid UI can
  display the right number.

Note: the orthogonal ``allow_kid_extension_without_otp`` field is
deliberately not exercised here. Today it has no runtime effect (the
extend-session endpoint never gates on it) and the field's only
job in 9.2 is to round-trip through PATCH + GET. That round-trip is
covered in the integration test for the PATCH endpoint.
"""

from __future__ import annotations

import os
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
from models.db_models import Base, Child, ChildSession, KidAccessGrant, Parent
from utils.db import get_db
from utils.jwt_helpers import issue_child_jwt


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


async def _seed_session(
    engine: Any,
    *,
    max_extensions_per_session: int | None,
) -> dict[str, Any]:
    """Insert a parent / child / grant / open session row + return JWT.

    Mirrors the fixture in ``test_session_extensions.py`` but parametrises
    the per-child override knob so tests can pin both override + inherit
    paths against the same setup.
    """
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    started_at = datetime.now(UTC) - timedelta(minutes=5)
    ends_at = datetime.now(UTC) + timedelta(minutes=25)
    cs_id = uuid.uuid4()
    jti = uuid.uuid4().hex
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
            link_token_nonce=os.urandom(32).hex(),
            session_minutes=30,
            max_extensions_per_session=max_extensions_per_session,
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
        cs = ChildSession(
            id=cs_id,
            child_id=child.id,
            jwt_jti=jti,
            started_at=started_at,
            ends_at=ends_at,
        )
        db.add(cs)
        await db.commit()
        token, _ = issue_child_jwt(
            str(child.id), str(cs_id), jti=jti, ttl_minutes=30
        )
    return {
        "child_id": str(child.id),
        "child_session_id": str(cs_id),
        "jwt": token,
        "jti": jti,
    }


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_per_child_cap_of_one_rejects_second_extension(
    client: TestClient, engine: Any
) -> None:
    """A child with cap=1 may extend once, then the second call is 400.

    The global default (``MAX_EXTENSIONS_PER_SESSION = 3``) MUST NOT
    leak through; the route reads ``Child.max_extensions_per_session``
    when present.
    """
    import asyncio

    setup = asyncio.get_event_loop().run_until_complete(
        _seed_session(engine, max_extensions_per_session=1)
    )

    first = client.post(
        "/api/chat/extend-session",
        json={"minutes": 15},
        headers=_h(setup["jwt"]),
    )
    assert first.status_code == 200, first.text
    new_jwt = first.json()["jwt"]

    second = client.post(
        "/api/chat/extend-session",
        json={"minutes": 15},
        headers=_h(new_jwt),
    )
    assert second.status_code == 400, second.text
    # The error message must reflect the per-child cap (1), not the
    # global default (3) — otherwise the kid UI surfaces a confusing
    # "Maximum 3" message even though the parent set 1.
    assert "Maximum 1 extensions per session" in second.json()["detail"]


def test_per_child_cap_of_zero_rejects_first_extension(
    client: TestClient, engine: Any
) -> None:
    """A child with cap=0 cannot extend at all — first call is rejected."""
    import asyncio

    setup = asyncio.get_event_loop().run_until_complete(
        _seed_session(engine, max_extensions_per_session=0)
    )

    res = client.post(
        "/api/chat/extend-session",
        json={"minutes": 15},
        headers=_h(setup["jwt"]),
    )
    assert res.status_code == 400, res.text
    assert "Maximum 0 extensions per session" in res.json()["detail"]


def test_null_per_child_cap_inherits_global_default(
    client: TestClient, engine: Any
) -> None:
    """``None`` means inherit — the global cap of 3 still applies.

    We don't burn 3 real extensions to prove this; instead we show the
    error path's effective cap matches the global.
    """
    import asyncio

    setup = asyncio.get_event_loop().run_until_complete(
        _seed_session(engine, max_extensions_per_session=None)
    )

    # First two extensions land cleanly under the global cap of 3.
    res1 = client.post(
        "/api/chat/extend-session",
        json={"minutes": 15},
        headers=_h(setup["jwt"]),
    )
    assert res1.status_code == 200, res1.text
    res2 = client.post(
        "/api/chat/extend-session",
        json={"minutes": 15},
        headers=_h(res1.json()["jwt"]),
    )
    assert res2.status_code == 200, res2.text
    # Third still under the cap.
    res3 = client.post(
        "/api/chat/extend-session",
        json={"minutes": 15},
        headers=_h(res2.json()["jwt"]),
    )
    assert res3.status_code == 200, res3.text
    # Fourth must be rejected with the GLOBAL message (3), confirming
    # we did not silently swap in some other number.
    res4 = client.post(
        "/api/chat/extend-session",
        json={"minutes": 15},
        headers=_h(res3.json()["jwt"]),
    )
    assert res4.status_code == 400, res4.text
    assert "Maximum 3 extensions per session" in res4.json()["detail"]
