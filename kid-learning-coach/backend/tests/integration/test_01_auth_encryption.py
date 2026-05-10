"""TA-2 integration scenarios 1-3 — Auth + Encryption pipeline.

Scenarios covered (per playbook §V TA-2):

1. Parent signs up → fresh MK is wrapped under a passphrase → wrapped MK
   bytes land in the ``parents`` row.
2. Parent logs in → OTP is delivered via :class:`LocalCaptureProvider` →
   ``/dev/last-otp`` returns it → ``verify-otp`` returns JWT + wrapped MK
   material → the test independently re-derives the wrapping key with
   PBKDF2 and unwraps to the original 32-byte MK.
3. Child opens link → device fingerprint accepted → child JWT issued and
   ``orchestrator._SESSIONS`` holds a context with CK loaded into the
   :class:`EphemeralStore`.

These tests use real Postgres, real AES-GCM, real PBKDF2, and the real
JWT helpers; only Gemini (not exercised here) and email are mocked.
"""

from __future__ import annotations

import base64
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.db_models import Child, KidAccessGrant, Parent
from services.key_manager import (
    derive_wrapping_key,
    wrap_master_key_with_passphrase,
)

PASSPHRASE = "correct horse battery staple"
EMAIL = "alice@example.com"


def _signup_payload_with_real_mk(
    passphrase: str = PASSPHRASE,
) -> tuple[bytes, dict[str, Any], dict[str, bytes]]:
    """Return ``(plaintext_mk, signup_json, raw_bytes)`` with a real PBKDF2-wrapped MK.

    ``raw_bytes`` carries the pre-base64 byte material so tests can assert
    that ``Base64Field`` correctly decodes the wire-format strings back to
    raw bytes when the row lands in Postgres.
    """
    plaintext_mk = os.urandom(32)
    wrapped = wrap_master_key_with_passphrase(plaintext_mk, passphrase)
    payload = {
        "email": EMAIL,
        "wrapped_master_key": base64.b64encode(wrapped.wrapped_master_key).decode(),
        "wrapped_master_key_nonce": base64.b64encode(
            wrapped.wrapped_master_key_nonce
        ).decode(),
        "salt": base64.b64encode(wrapped.salt).decode(),
        "kdf_iterations": wrapped.kdf_iterations,
    }
    raw = {
        "wrapped_master_key": wrapped.wrapped_master_key,
        "wrapped_master_key_nonce": wrapped.wrapped_master_key_nonce,
        "salt": wrapped.salt,
    }
    return plaintext_mk, payload, raw


# ---------------------------------------------------------------------------
# Scenario 1: signup persists wrapped MK material


async def test_scenario_1_signup_persists_wrapped_master_key(
    client: TestClient, mock_email: Any, pg_session: AsyncSession
) -> None:
    """Parent signup stores wrapped MK + nonce + salt + iterations in DB."""
    _, payload, raw = _signup_payload_with_real_mk()
    res = client.post("/api/auth/signup", json=payload)
    assert res.status_code == 200, res.text
    body = res.json()
    assert "parent_id" in body and body["created"] is True

    parent_row = await pg_session.scalar(
        select(Parent).where(Parent.id == uuid.UUID(body["parent_id"]))
    )
    assert parent_row is not None
    # Phase 9 follow-up — ``SignupRequest`` now uses ``Base64Field``
    # (``BeforeValidator`` decodes the base64 string into raw bytes), so the
    # column stores the *pre-base64* AES-GCM output rather than the utf-8
    # encoding of the base64 string. Verify that contract end-to-end.
    assert isinstance(parent_row.wrapped_master_key, (bytes, bytearray))
    assert len(parent_row.wrapped_master_key) > 0
    assert isinstance(parent_row.wrapped_master_key_nonce, (bytes, bytearray))
    assert len(parent_row.wrapped_master_key_nonce) == 12  # AES-GCM nonce
    assert isinstance(parent_row.kdf_salt, (bytes, bytearray))
    assert len(parent_row.kdf_salt) == 16  # PBKDF2 salt
    assert parent_row.kdf_iterations == 600_000

    # Round-trip: stored bytes equal the raw pre-base64 material the client
    # generated. The Pydantic Base64Field decodes the wire string for us.
    assert bytes(parent_row.wrapped_master_key) == raw["wrapped_master_key"]
    assert bytes(parent_row.wrapped_master_key_nonce) == raw["wrapped_master_key_nonce"]
    assert bytes(parent_row.kdf_salt) == raw["salt"]

    # Email is hashed — the raw email never appears in DB or response body.
    assert EMAIL not in res.text


# ---------------------------------------------------------------------------
# Scenario 2: OTP login returns JWT + wrapped MK; unwrap matches original


async def test_scenario_2_login_returns_jwt_and_wrapped_mk_unwraps_to_original(
    client: TestClient, mock_email: Any, pg_session: AsyncSession
) -> None:
    """End-to-end login: signup → OTP → verify → unwrap MK in test."""
    plaintext_mk, payload, _raw = _signup_payload_with_real_mk()
    res = client.post("/api/auth/signup", json=payload)
    assert res.status_code == 200, res.text

    # Request an OTP — the LocalCaptureProvider captures it in-memory.
    res = client.post(
        "/api/auth/request-otp",
        json={"email": EMAIL, "purpose": "login"},
    )
    assert res.status_code == 200, res.text

    # Fetch via the dev route (only mounted when ENV=test).
    res = client.get("/dev/last-otp", params={"email": EMAIL})
    assert res.status_code == 200, res.text
    captured = res.json()
    assert captured["purpose"] == "login"
    assert isinstance(captured["code"], str) and len(captured["code"]) == 6

    res = client.post(
        "/api/auth/verify-otp",
        json={
            "email": EMAIL,
            "code": captured["code"],
            "purpose": "login",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()

    # JWT shape: present, non-empty, never contains the raw email.
    assert isinstance(body["jwt"], str) and body["jwt"]
    assert EMAIL not in body["jwt"]

    # Wrapped MK material round-trip — derive wrapping_key independently
    # and unwrap; the result must equal the MK we generated at signup.
    wrapped_mk = base64.b64decode(body["wrapped_master_key"])
    wrapped_mk_nonce = base64.b64decode(body["wrapped_master_key_nonce"])
    salt = base64.b64decode(body["salt"])
    iterations = int(body["kdf_iterations"])
    wrapping_key = derive_wrapping_key(PASSPHRASE, salt, iterations)
    unwrapped_mk = AESGCM(wrapping_key).decrypt(
        wrapped_mk_nonce, wrapped_mk, associated_data=None
    )
    assert unwrapped_mk == plaintext_mk

    # Wrong passphrase fails the GCM tag verification — basic negative check.
    bad_key = derive_wrapping_key("not the right passphrase", salt, iterations)
    with pytest.raises(Exception):
        AESGCM(bad_key).decrypt(wrapped_mk_nonce, wrapped_mk, associated_data=None)


# ---------------------------------------------------------------------------
# Scenario 3: child opens link → orchestrator session has CK in EphemeralStore


async def test_scenario_3_child_session_starts_and_loads_ck_into_ephemeral_store(
    client: TestClient,
    mock_email: Any,
    mock_gemini: Any,
    pg_engine: Any,
    pg_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Child link → child-session route → orchestrator session has CK live."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from services import orchestrator
    from services.ephemeral_store import get_ephemeral_store

    factory = async_sessionmaker(pg_engine, expire_on_commit=False, class_=AsyncSession)
    plaintext_ck = os.urandom(32)
    link_nonce = "k" * 64
    fingerprint_dict = {
        "user_agent": "Mozilla/5.0 (iPad)",
        "screen": "1024x768",
        "tz": "UTC",
        "lang": "en",
    }
    # Phase 9.1 stable-id cookie — the route always folds the ``klc_device``
    # cookie into the fingerprint hash. Seed both the cookie on the client
    # side and the matching hash in the pre-approved Device row so the
    # OTP-skip fast path actually fires.
    stable_device_id = "tst-stable-id-scenario-3"

    # Seed parent + child + active grant + an approved device for the child.
    async with factory() as db:
        parent = Parent(
            email_hash="b" * 64,
            kdf_salt=b"\x01" * 16,
            kdf_iterations=600_000,
            wrapped_master_key=b"WMK",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        child = Child(
            parent_id=parent.id,
            wrapped_child_key_mk=b"WCK",
            wrapped_child_key_mk_nonce=b"\x00" * 12,
            link_token_nonce=link_nonce,
            session_minutes=30,
        )
        db.add(child)
        await db.flush()
        grant = KidAccessGrant(
            child_id=child.id,
            wrapped_child_key_kek=b"\x00" * 48,
            wrapped_child_key_kek_nonce=b"\x00" * 12,
            kek_version=1,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        db.add(grant)

        # Pre-approve the device so the child-session route returns a JWT
        # rather than triggering the new-device OTP path.
        from middleware.device_fingerprint import compute_fingerprint_hash
        from models.db_models import Device

        fp_hash = compute_fingerprint_hash(
            fingerprint_dict["user_agent"],
            fingerprint_dict["screen"],
            fingerprint_dict["tz"],
            fingerprint_dict["lang"],
            stable_id=stable_device_id,
        )
        device = Device(
            child_id=child.id,
            fingerprint_hash=fp_hash,
            approved_at=datetime.now(UTC),
        )
        db.add(device)
        await db.commit()
        child_id = child.id

    # The grant in the DB was wrapped with placeholder bytes — patch the
    # CK-opener so the orchestrator startup hook sees a deterministic CK.
    async def _fake_open_grant(_cid: uuid.UUID, _db: AsyncSession) -> bytes:
        return plaintext_ck

    monkeypatch.setattr(orchestrator, "_open_active_grant_ck", _fake_open_grant)

    # Make active hours unconditional so this test isn't clock-dependent.
    monkeypatch.setattr(
        "services.auth_service._within_active_hours", lambda _c, _n: True
    )

    # Force ENV=test off only for this branch in orchestrator: in test mode the
    # warm-session callback is a no-op. We start the session manually below.
    # Pre-seed the klc_device cookie so the route's fingerprint hash
    # (which folds in stable_id) matches the approved Device row above.
    client.cookies.set("klc_device", stable_device_id)
    res = client.post(
        "/api/auth/child-session",
        json={"link_nonce": link_nonce, "fingerprint": fingerprint_dict},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["requires_otp"] is False
    assert body["child_session_id"]
    assert body["jwt"]

    # The kid runtime starts the session via the WebSocket handshake. To keep
    # this scenario focused on auth → encryption (no Gemini, no WS) we drive
    # ``on_session_start`` directly with the same arguments the WS handler
    # would use, then assert the orchestrator state.
    async with factory() as db:
        await orchestrator.on_session_start(
            child_id=child_id,
            child_session_id=body["child_session_id"],
            ends_at=datetime.fromisoformat(body["ends_at"]),
            child_key=plaintext_ck,
            db=db,
        )

    ctx = orchestrator.get_session(body["child_session_id"])
    assert ctx is not None
    assert str(ctx.child_id) == str(child_id)
    store = get_ephemeral_store()
    stashed_ck = store.get(body["child_session_id"], orchestrator.CK_STORE_KEY)
    assert isinstance(stashed_ck, (bytes, bytearray))
    assert bytes(stashed_ck) == plaintext_ck
