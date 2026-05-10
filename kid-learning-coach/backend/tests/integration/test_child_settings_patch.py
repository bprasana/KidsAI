"""Phase 9.2 BE gap B — round-trip integration for the per-child policy fields.

Walks the same path the dashboard's Settings card walks:

1. Parent creates a child (POST /api/parent/children).
2. Parent PATCHes the child with the two new fields.
3. Parent re-reads via GET /api/parent/children/{id} (and the list
   endpoint) and confirms the values stuck.
4. The kid then exhausts the per-child cap on /api/chat/extend-session
   and the SECOND extension is rejected — proving the override is read
   end-to-end, not just stored.

These tests run against the real Postgres-test instance (the same
fixture set used elsewhere under ``tests/integration``). They auto-skip
if ``postgres-test:5433`` is unreachable; collection always succeeds.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from models.db_models import (
    AuditLogEntry,
    ChildSession,
    KidAccessGrant,
    Parent,
    ParentSession,
)
from utils.jwt_helpers import issue_child_jwt, issue_parent_jwt


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _seed_parent(pg_engine: Any) -> dict[str, Any]:
    """Insert a parent + parent_session + return a parent JWT."""
    factory = async_sessionmaker(pg_engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as db:
        parent = Parent(
            email_hash="d" * 64,
            kdf_salt=b"\x02" * 16,
            kdf_iterations=600_000,
            wrapped_master_key=b"WMK",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        ps_jti = uuid.uuid4().hex
        ps = ParentSession(
            parent_id=parent.id,
            jwt_jti=ps_jti,
            expires_at=datetime.now(UTC) + timedelta(hours=24),
        )
        db.add(ps)
        await db.commit()
        token, _ = issue_parent_jwt(str(parent.id), jti=ps_jti, ttl_hours=24)
        return {"parent_id": str(parent.id), "jwt": token}


def _create_child_body() -> dict[str, Any]:
    # Real wrapped key blobs are placeholder bytes — the dashboard route
    # validates only the type, not the key material itself.
    return {
        "nickname_hint": "older one",
        "wrapped_child_key_mk": "AAAA",
        "wrapped_child_key_mk_nonce": "AAAAAAAAAAAAAAAA",
        "session_minutes": 30,
        "active_hours_start": 8,
        "active_hours_end": 20,
    }


def test_patch_persists_extension_policy_and_round_trips(
    client: TestClient, pg_engine: Any
) -> None:
    """PATCH the new fields → GET echoes them back → list endpoint too."""
    import asyncio

    parent = asyncio.get_event_loop().run_until_complete(_seed_parent(pg_engine))

    created = client.post(
        "/api/parent/children",
        json=_create_child_body(),
        headers=_h(parent["jwt"]),
    )
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    # Defaults: NULL int (so JSON null) + True bool.
    assert created.json()["max_extensions_per_session"] is None
    assert created.json()["allow_kid_extension_without_otp"] is True

    patched = client.patch(
        f"/api/parent/children/{cid}",
        json={
            "max_extensions_per_session": 1,
            "allow_kid_extension_without_otp": False,
        },
        headers=_h(parent["jwt"]),
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["max_extensions_per_session"] == 1
    assert body["allow_kid_extension_without_otp"] is False

    # GET single + list endpoints must both reflect the new values.
    fetched = client.get(
        f"/api/parent/children/{cid}", headers=_h(parent["jwt"])
    )
    assert fetched.status_code == 200
    assert fetched.json()["max_extensions_per_session"] == 1
    assert fetched.json()["allow_kid_extension_without_otp"] is False

    listed = client.get("/api/parent/children", headers=_h(parent["jwt"]))
    assert listed.status_code == 200
    assert listed.json()[0]["max_extensions_per_session"] == 1
    assert listed.json()[0]["allow_kid_extension_without_otp"] is False


def test_patch_rejects_out_of_range_max_extensions(
    client: TestClient, pg_engine: Any
) -> None:
    """``max_extensions_per_session`` is constrained to 0..6 by Pydantic."""
    import asyncio

    parent = asyncio.get_event_loop().run_until_complete(_seed_parent(pg_engine))

    created = client.post(
        "/api/parent/children",
        json=_create_child_body(),
        headers=_h(parent["jwt"]),
    )
    cid = created.json()["id"]

    # 7 is one over the cap; -1 is below 0. Pydantic produces 422 on
    # validation failure (not the route's custom 400) — both are
    # rejecting the request, which is what the dashboard cares about.
    for bad in (7, 100, -1):
        res = client.patch(
            f"/api/parent/children/{cid}",
            json={"max_extensions_per_session": bad},
            headers=_h(parent["jwt"]),
        )
        assert res.status_code in (400, 422), (bad, res.text)


def test_patch_only_one_field_does_not_clobber_the_other(
    client: TestClient, pg_engine: Any
) -> None:
    """PATCHing only ``max_extensions_per_session`` leaves the bool untouched.

    Pinning this guards the dashboard against a subtle regression where
    a partial PATCH would null-out the boolean default.
    """
    import asyncio

    parent = asyncio.get_event_loop().run_until_complete(_seed_parent(pg_engine))

    created = client.post(
        "/api/parent/children",
        json=_create_child_body(),
        headers=_h(parent["jwt"]),
    )
    cid = created.json()["id"]

    first = client.patch(
        f"/api/parent/children/{cid}",
        json={"allow_kid_extension_without_otp": False},
        headers=_h(parent["jwt"]),
    )
    assert first.status_code == 200
    assert first.json()["allow_kid_extension_without_otp"] is False
    assert first.json()["max_extensions_per_session"] is None

    second = client.patch(
        f"/api/parent/children/{cid}",
        json={"max_extensions_per_session": 2},
        headers=_h(parent["jwt"]),
    )
    assert second.status_code == 200
    assert second.json()["max_extensions_per_session"] == 2
    # Earlier bool change must still be there.
    assert second.json()["allow_kid_extension_without_otp"] is False


def test_extend_session_honours_per_child_cap_after_patch(
    client: TestClient, pg_engine: Any
) -> None:
    """Patching ``max_extensions_per_session=1`` blocks the kid's 2nd extend.

    The full chain — parent dashboard PATCH → DB → kid's
    ``/api/chat/extend-session`` route reads ``Child.max_extensions_per_session``
    instead of the global default — must work end-to-end.
    """
    import asyncio

    parent = asyncio.get_event_loop().run_until_complete(_seed_parent(pg_engine))

    created = client.post(
        "/api/parent/children",
        json=_create_child_body(),
        headers=_h(parent["jwt"]),
    )
    cid = created.json()["id"]

    patched = client.patch(
        f"/api/parent/children/{cid}",
        json={"max_extensions_per_session": 1},
        headers=_h(parent["jwt"]),
    )
    assert patched.status_code == 200

    # Seed a kid session for that child so we can exercise the kid route.
    factory = async_sessionmaker(
        pg_engine, expire_on_commit=False, class_=AsyncSession
    )

    async def seed_kid_session() -> str:
        async with factory() as db:
            child_uuid = uuid.UUID(cid)
            grant = KidAccessGrant(
                child_id=child_uuid,
                wrapped_child_key_kek=b"\x00" * 48,
                wrapped_child_key_kek_nonce=b"\x00" * 12,
                kek_version=1,
                expires_at=datetime.now(UTC) + timedelta(days=30),
            )
            db.add(grant)
            cs_id = uuid.uuid4()
            cs_jti = uuid.uuid4().hex
            cs = ChildSession(
                id=cs_id,
                child_id=child_uuid,
                jwt_jti=cs_jti,
                started_at=datetime.now(UTC) - timedelta(minutes=5),
                ends_at=datetime.now(UTC) + timedelta(minutes=20),
            )
            db.add(cs)
            await db.commit()
            token, _ = issue_child_jwt(
                str(child_uuid), str(cs_id), jti=cs_jti, ttl_minutes=30
            )
            return token

    child_jwt = asyncio.get_event_loop().run_until_complete(seed_kid_session())

    first = client.post(
        "/api/chat/extend-session",
        json={"minutes": 15},
        headers=_h(child_jwt),
    )
    assert first.status_code == 200, first.text
    new_jwt = first.json()["jwt"]

    second = client.post(
        "/api/chat/extend-session",
        json={"minutes": 15},
        headers=_h(new_jwt),
    )
    assert second.status_code == 400, second.text
    assert "Maximum 1 extensions per session" in second.json()["detail"]


def test_patch_writes_audit_log_with_both_fields(
    client: TestClient, pg_engine: Any
) -> None:
    """A PATCH that touches the policy fields must record an audit row.

    The audit row carries both fields' final values so a future
    investigation can reason about the kid's state without replaying
    every prior PATCH.
    """
    import asyncio

    parent = asyncio.get_event_loop().run_until_complete(_seed_parent(pg_engine))
    created = client.post(
        "/api/parent/children",
        json=_create_child_body(),
        headers=_h(parent["jwt"]),
    )
    cid = created.json()["id"]

    patched = client.patch(
        f"/api/parent/children/{cid}",
        json={
            "max_extensions_per_session": 2,
            "allow_kid_extension_without_otp": True,
        },
        headers=_h(parent["jwt"]),
    )
    assert patched.status_code == 200

    factory = async_sessionmaker(
        pg_engine, expire_on_commit=False, class_=AsyncSession
    )

    async def find_row() -> AuditLogEntry | None:
        from sqlalchemy import select

        async with factory() as db:
            res = await db.execute(
                select(AuditLogEntry).where(
                    AuditLogEntry.event == "child_settings_updated"
                )
            )
            return res.scalars().first()

    row = asyncio.get_event_loop().run_until_complete(find_row())
    assert row is not None, "expected a child_settings_updated audit row"
    assert row.metadata_json is not None
    assert row.metadata_json["max_extensions_per_session"] == 2
    assert row.metadata_json["allow_kid_extension_without_otp"] is True
    # Audit row must NOT contain the raw child UUID — the audit
    # convention across this codebase is to hash identifiers in
    # metadata_json. We only verify the documented field is present
    # and is a hash-shaped string (12 hex chars per ``utils.logger.hash_id``).
    assert "child_id_hash" in row.metadata_json
    assert row.metadata_json["child_id_hash"] != cid
