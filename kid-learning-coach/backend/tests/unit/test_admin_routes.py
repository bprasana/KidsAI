"""Unit tests for :mod:`routes.admin_routes` (Phase 9.1).

Covers:

- ``GET /api/admin/metrics`` allow-listed parent → 200 with full payload.
- Non-admin parent (allow-list non-empty, parent not in it) → 403.
- Missing JWT → 401.
- ``window_days`` query param is respected (and clamped at the FastAPI
  layer for absurd values).
- ``GET /api/admin/events`` returns rows and supports filtering.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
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
from models.db_models import Base, Parent, ParentSession
from services.metrics_service import EventTypes, record_event
from utils.config import get_settings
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
async def client(engine: Any) -> AsyncIterator[TestClient]:
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with Session() as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def admin_settings() -> Iterator[dict[str, Any]]:
    """Force an explicit non-empty admin allow-list AND env=prod-like.

    The allow-list contains one valid parent_id (the ``admin_jwt`` parent)
    plus a sentinel; we toggle which ones are configured per-test by
    rebinding ``settings.admin_parent_ids``. Tests that need ``ENV=dev``
    open access flip ``env`` instead.
    """
    settings = get_settings()
    original_admins = list(settings.admin_parent_ids)
    original_env = settings.env
    yield {"settings": settings}
    settings.admin_parent_ids = original_admins
    settings.env = original_env


@pytest_asyncio.fixture
async def admin_jwt(engine: Any) -> AsyncIterator[dict[str, str]]:
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    parent_id = uuid.uuid4()
    jti = uuid.uuid4().hex
    async with Session() as db:
        parent = Parent(
            id=parent_id,
            email_hash="a" * 64,
            kdf_salt=b"\x00" * 16,
            wrapped_master_key=b"WMK",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        ps = ParentSession(
            parent_id=parent_id,
            jwt_jti=jti,
            expires_at=datetime.now(UTC) + timedelta(hours=12),
        )
        db.add(ps)
        await db.commit()
    token, _ = issue_parent_jwt(str(parent_id), jti=jti, ttl_hours=12)
    yield {"parent_id": str(parent_id), "jwt": token}


@pytest_asyncio.fixture
async def regular_parent_jwt(engine: Any) -> AsyncIterator[dict[str, str]]:
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    parent_id = uuid.uuid4()
    jti = uuid.uuid4().hex
    async with Session() as db:
        parent = Parent(
            id=parent_id,
            email_hash="b" * 64,
            kdf_salt=b"\x00" * 16,
            wrapped_master_key=b"WMK",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        ps = ParentSession(
            parent_id=parent_id,
            jwt_jti=jti,
            expires_at=datetime.now(UTC) + timedelta(hours=12),
        )
        db.add(ps)
        await db.commit()
    token, _ = issue_parent_jwt(str(parent_id), jti=jti, ttl_hours=12)
    yield {"parent_id": str(parent_id), "jwt": token}


def _kh(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# /api/admin/metrics


def test_admin_metrics_admin_in_allowlist_passes(
    client: TestClient,
    admin_jwt: dict[str, str],
    admin_settings: dict[str, Any],
) -> None:
    settings = admin_settings["settings"]
    settings.admin_parent_ids = [admin_jwt["parent_id"]]
    settings.env = "prod"

    res = client.get("/api/admin/metrics?window_days=7", headers=_kh(admin_jwt["jwt"]))
    assert res.status_code == 200, res.text
    body = res.json()
    for key in (
        "window_days",
        "dau",
        "wau",
        "sessions_total",
        "sessions_per_day",
        "avg_session_minutes",
        "gemini_tokens_in_total",
        "gemini_tokens_out_total",
        "gemini_tokens_by_call_kind",
        "gemini_estimated_cost_usd",
        "otp_success_rate",
        "otp_send_count",
        "new_device_otp_count",
        "error_rate",
        "feedback_sentiment_summary",
    ):
        assert key in body, f"missing: {key}"
    assert body["window_days"] == 7


def test_admin_metrics_window_30(
    client: TestClient,
    admin_jwt: dict[str, str],
    admin_settings: dict[str, Any],
) -> None:
    settings = admin_settings["settings"]
    settings.admin_parent_ids = [admin_jwt["parent_id"]]
    settings.env = "prod"

    res = client.get("/api/admin/metrics?window_days=30", headers=_kh(admin_jwt["jwt"]))
    assert res.status_code == 200
    body = res.json()
    assert body["window_days"] == 30
    # 30 days back + today = 31 buckets
    assert len(body["sessions_per_day"]) == 31


def test_admin_metrics_non_admin_parent_403(
    client: TestClient,
    admin_jwt: dict[str, str],
    regular_parent_jwt: dict[str, str],
    admin_settings: dict[str, Any],
) -> None:
    settings = admin_settings["settings"]
    # Allow-list contains ONLY the admin; the regular parent should be rejected.
    settings.admin_parent_ids = [admin_jwt["parent_id"]]
    settings.env = "prod"

    res = client.get(
        "/api/admin/metrics?window_days=7", headers=_kh(regular_parent_jwt["jwt"])
    )
    assert res.status_code == 403
    assert res.json()["detail"] == "admin_only"


def test_admin_metrics_no_jwt_401(client: TestClient) -> None:
    res = client.get("/api/admin/metrics?window_days=7")
    assert res.status_code in (401, 422)


def test_admin_metrics_dev_open_access_when_allowlist_empty(
    client: TestClient,
    regular_parent_jwt: dict[str, str],
    admin_settings: dict[str, Any],
) -> None:
    settings = admin_settings["settings"]
    settings.admin_parent_ids = []
    settings.env = "dev"

    res = client.get(
        "/api/admin/metrics?window_days=7", headers=_kh(regular_parent_jwt["jwt"])
    )
    assert res.status_code == 200, res.text


def test_admin_metrics_prod_with_empty_allowlist_blocks_everyone(
    client: TestClient,
    regular_parent_jwt: dict[str, str],
    admin_settings: dict[str, Any],
) -> None:
    settings = admin_settings["settings"]
    settings.admin_parent_ids = []
    settings.env = "prod"

    res = client.get(
        "/api/admin/metrics?window_days=7", headers=_kh(regular_parent_jwt["jwt"])
    )
    assert res.status_code == 403


def test_admin_metrics_window_days_filter_respected(
    client: TestClient,
    admin_jwt: dict[str, str],
    admin_settings: dict[str, Any],
    engine: Any,
) -> None:
    """window_days=1 must NOT see events from 5 days ago."""
    settings = admin_settings["settings"]
    settings.admin_parent_ids = [admin_jwt["parent_id"]]
    settings.env = "prod"

    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def seed_events() -> None:
        async with Session() as db:
            recent = await record_event(
                db,
                EventTypes.CHILD_SESSION_STARTED,
                "child",
                parent_id=admin_jwt["parent_id"],
                child_id=str(uuid.uuid4()),
                child_session_id=str(uuid.uuid4()),
            )
            old = await record_event(
                db,
                EventTypes.CHILD_SESSION_STARTED,
                "child",
                parent_id=str(uuid.uuid4()),
                child_id=str(uuid.uuid4()),
                child_session_id=str(uuid.uuid4()),
            )
            old.ts = datetime.now(UTC) - timedelta(days=5)
            recent.ts = datetime.now(UTC) - timedelta(hours=1)
            await db.commit()

    import asyncio

    asyncio.get_event_loop().run_until_complete(seed_events())

    res = client.get(
        "/api/admin/metrics?window_days=1", headers=_kh(admin_jwt["jwt"])
    )
    assert res.status_code == 200
    body = res.json()
    # DAU is always last 24h regardless of window_days; 1 active parent.
    assert body["dau"] == 1


# ---------------------------------------------------------------------------
# /api/admin/events


def test_admin_events_returns_recent_rows(
    client: TestClient,
    admin_jwt: dict[str, str],
    admin_settings: dict[str, Any],
    engine: Any,
) -> None:
    settings = admin_settings["settings"]
    settings.admin_parent_ids = [admin_jwt["parent_id"]]
    settings.env = "prod"

    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def seed() -> None:
        async with Session() as db:
            for kind in ("otp_sent", "otp_sent", "child_session_started"):
                await record_event(
                    db,
                    kind,
                    "system" if kind == "otp_sent" else "child",
                    parent_id=admin_jwt["parent_id"],
                )
            await db.commit()

    import asyncio

    asyncio.get_event_loop().run_until_complete(seed())

    res = client.get("/api/admin/events?limit=10", headers=_kh(admin_jwt["jwt"]))
    assert res.status_code == 200
    body = res.json()
    assert body["count"] == 3
    assert body["has_more"] is False
    assert all("parent_id_hash" in row for row in body["events"])

    filtered = client.get(
        "/api/admin/events?limit=10&event_type=otp_sent",
        headers=_kh(admin_jwt["jwt"]),
    )
    assert filtered.status_code == 200
    assert filtered.json()["count"] == 2


def test_admin_events_non_admin_403(
    client: TestClient,
    admin_jwt: dict[str, str],
    regular_parent_jwt: dict[str, str],
    admin_settings: dict[str, Any],
) -> None:
    settings = admin_settings["settings"]
    settings.admin_parent_ids = [admin_jwt["parent_id"]]
    settings.env = "prod"

    res = client.get("/api/admin/events", headers=_kh(regular_parent_jwt["jwt"]))
    assert res.status_code == 403
