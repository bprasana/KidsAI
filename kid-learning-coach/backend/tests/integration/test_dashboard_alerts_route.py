"""Integration tests for ``GET /api/dashboard/alerts``.

These tests exercise the full HTTP surface against the real Postgres
test database (the same pattern as ``test_04_dashboard_decryption.py``):
JWT extraction, ``require_parent_jwt`` middleware, the
``alerts_service.compute_pending_alerts`` read path, and the response
shape consumed by ``frontend/src/hooks/useAlerts.ts``.

The whole module skips cleanly if ``postgres-test`` (port 5433) is not
reachable — see ``tests/integration/conftest.py``.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from models.db_models import (
    Child,
    Device,
    OtpChallenge,
    Parent,
    ParentSession,
)
from services import alert_service as legacy_alert_module
from utils.config import get_settings
from utils.jwt_helpers import issue_parent_jwt
from utils.logger import hash_id


@pytest_asyncio.fixture
async def parent_with_pending_alert(
    pg_engine: Any,
) -> AsyncIterator[dict[str, Any]]:
    """Insert a parent + parent_session + child + device + new_device OTP.

    Returns a dict with the JWT and the resolved IDs so each test can
    assert on the wire shape end-to-end.
    """
    factory = async_sessionmaker(pg_engine, expire_on_commit=False, class_=AsyncSession)
    settings = get_settings()
    legacy_alert_module.reset_alert_state()
    async with factory() as db:
        parent = Parent(
            email_hash="d" * 64,
            kdf_salt=b"\x01" * 16,
            kdf_iterations=600_000,
            wrapped_master_key=b"WMK",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        child = Child(
            parent_id=parent.id,
            nickname_hint="Buddy",
            wrapped_child_key_mk=b"WCK",
            wrapped_child_key_mk_nonce=b"\x00" * 12,
            link_token_nonce=secrets.token_hex(32),
            session_minutes=30,
            active_hours_start=0,
            active_hours_end=24,
        )
        db.add(child)
        await db.flush()
        device = Device(
            child_id=child.id,
            fingerprint_hash="c" * 64,
        )
        db.add(device)
        await db.flush()
        challenge = OtpChallenge(
            parent_id=parent.id,
            purpose="new_device",
            code_hash="h" * 64,
            attempts=0,
            created_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            context_json={
                "pending_device_id": str(device.id),
                "child_id_hash": hash_id(str(child.id)),
            },
        )
        db.add(challenge)

        ps_jti = uuid.uuid4().hex
        ps = ParentSession(
            parent_id=parent.id,
            jwt_jti=ps_jti,
            expires_at=datetime.now(UTC) + timedelta(hours=settings.jwt_ttl_hours),
        )
        db.add(ps)
        await db.commit()

        token, _ = issue_parent_jwt(
            str(parent.id), jti=ps_jti, ttl_hours=settings.jwt_ttl_hours
        )
        out = {
            "parent_id": str(parent.id),
            "child_id": str(child.id),
            "device_fp": device.fingerprint_hash,
            "jwt": token,
        }
    yield out
    legacy_alert_module.reset_alert_state()


def _h(jwt: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {jwt}"}


# ---------------------------------------------------------------------------


def test_alerts_endpoint_requires_parent_jwt(client: TestClient) -> None:
    """No Authorization header → 401/422 (FastAPI may 422 on missing header)."""
    res = client.get("/api/dashboard/alerts")
    assert res.status_code in (401, 422)

    bad = client.get(
        "/api/dashboard/alerts",
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert bad.status_code == 401


def test_alerts_endpoint_returns_pending_new_device_alert(
    client: TestClient, parent_with_pending_alert: dict[str, Any]
) -> None:
    """Happy path: parent has one pending new_device challenge → wire shape."""
    res = client.get(
        "/api/dashboard/alerts", headers=_h(parent_with_pending_alert["jwt"])
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert "alerts" in body
    assert isinstance(body["alerts"], list)
    assert len(body["alerts"]) == 1

    alert = body["alerts"][0]
    assert alert["kind"] == "new_device"
    assert alert["child_id"] == parent_with_pending_alert["child_id"]
    assert alert["child_nickname_hint"] == "Buddy"
    assert alert["device_id_hash"] == parent_with_pending_alert["device_fp"]
    # ISO-8601 string is what the frontend hook expects
    assert isinstance(alert["otp_sent_at"], str) and alert["otp_sent_at"]
    # Email cache was reset in the fixture → unknown → null
    assert alert["parent_email_hint"] is None


def test_alerts_endpoint_returns_empty_list_when_no_challenges(
    client: TestClient, pg_engine: Any
) -> None:
    """Parent with no pending challenges → ``{"alerts": []}``, not 404."""
    factory = async_sessionmaker(pg_engine, expire_on_commit=False, class_=AsyncSession)
    settings = get_settings()
    import asyncio

    async def setup() -> str:
        async with factory() as db:
            parent = Parent(
                email_hash="e" * 64,
                kdf_salt=b"\x01" * 16,
                kdf_iterations=600_000,
                wrapped_master_key=b"WMK",
                wrapped_master_key_nonce=b"\x00" * 12,
            )
            db.add(parent)
            await db.flush()
            ps_jti = uuid.uuid4().hex
            db.add(
                ParentSession(
                    parent_id=parent.id,
                    jwt_jti=ps_jti,
                    expires_at=datetime.now(UTC)
                    + timedelta(hours=settings.jwt_ttl_hours),
                )
            )
            await db.commit()
            token, _ = issue_parent_jwt(
                str(parent.id), jti=ps_jti, ttl_hours=settings.jwt_ttl_hours
            )
            return token

    token = asyncio.get_event_loop().run_until_complete(setup())
    res = client.get("/api/dashboard/alerts", headers=_h(token))
    assert res.status_code == 200
    assert res.json() == {"alerts": []}


def test_alerts_endpoint_emits_masked_email_hint_when_known(
    client: TestClient, parent_with_pending_alert: dict[str, Any]
) -> None:
    """If the parent's email is in the in-process cache, the wire shape
    includes the masked hint so the UI can pre-fill the verify-otp form."""
    legacy_alert_module.remember_parent_email(
        parent_with_pending_alert["parent_id"], "ramesh@gmail.com"
    )
    res = client.get(
        "/api/dashboard/alerts", headers=_h(parent_with_pending_alert["jwt"])
    )
    assert res.status_code == 200
    body = res.json()
    assert body["alerts"][0]["parent_email_hint"] == "ram***@gmail.com"


def test_alerts_endpoint_does_not_leak_other_parents_alerts(
    client: TestClient, pg_engine: Any
) -> None:
    """Parent A's pending challenge must NOT appear in Parent B's response."""
    factory = async_sessionmaker(pg_engine, expire_on_commit=False, class_=AsyncSession)
    settings = get_settings()
    import asyncio

    async def setup() -> tuple[str, str]:
        async with factory() as db:
            # Parent A — owns a pending challenge.
            parent_a = Parent(
                email_hash="1" * 64,
                kdf_salt=b"\x01" * 16,
                kdf_iterations=600_000,
                wrapped_master_key=b"WMK",
                wrapped_master_key_nonce=b"\x00" * 12,
            )
            db.add(parent_a)
            await db.flush()
            child_a = Child(
                parent_id=parent_a.id,
                nickname_hint="A",
                wrapped_child_key_mk=b"WCK",
                wrapped_child_key_mk_nonce=b"\x00" * 12,
                link_token_nonce=secrets.token_hex(32),
                session_minutes=30,
                active_hours_start=0,
                active_hours_end=24,
            )
            db.add(child_a)
            await db.flush()
            dev_a = Device(child_id=child_a.id, fingerprint_hash="9" * 64)
            db.add(dev_a)
            await db.flush()
            db.add(
                OtpChallenge(
                    parent_id=parent_a.id,
                    purpose="new_device",
                    code_hash="h" * 64,
                    attempts=0,
                    created_at=datetime.now(UTC),
                    expires_at=datetime.now(UTC) + timedelta(minutes=5),
                    context_json={
                        "pending_device_id": str(dev_a.id),
                        "child_id_hash": hash_id(str(child_a.id)),
                    },
                )
            )

            # Parent B — clean, no challenges.
            parent_b = Parent(
                email_hash="2" * 64,
                kdf_salt=b"\x02" * 16,
                kdf_iterations=600_000,
                wrapped_master_key=b"WMK",
                wrapped_master_key_nonce=b"\x00" * 12,
            )
            db.add(parent_b)
            await db.flush()
            ps_b_jti = uuid.uuid4().hex
            db.add(
                ParentSession(
                    parent_id=parent_b.id,
                    jwt_jti=ps_b_jti,
                    expires_at=datetime.now(UTC)
                    + timedelta(hours=settings.jwt_ttl_hours),
                )
            )
            ps_a_jti = uuid.uuid4().hex
            db.add(
                ParentSession(
                    parent_id=parent_a.id,
                    jwt_jti=ps_a_jti,
                    expires_at=datetime.now(UTC)
                    + timedelta(hours=settings.jwt_ttl_hours),
                )
            )
            await db.commit()
            jwt_a, _ = issue_parent_jwt(
                str(parent_a.id), jti=ps_a_jti, ttl_hours=settings.jwt_ttl_hours
            )
            jwt_b, _ = issue_parent_jwt(
                str(parent_b.id), jti=ps_b_jti, ttl_hours=settings.jwt_ttl_hours
            )
            return jwt_a, jwt_b

    jwt_a, jwt_b = asyncio.get_event_loop().run_until_complete(setup())

    res_a = client.get("/api/dashboard/alerts", headers=_h(jwt_a))
    assert res_a.status_code == 200
    assert len(res_a.json()["alerts"]) == 1

    res_b = client.get("/api/dashboard/alerts", headers=_h(jwt_b))
    assert res_b.status_code == 200
    assert res_b.json() == {"alerts": []}
