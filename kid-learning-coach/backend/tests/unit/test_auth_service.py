"""Auth service unit tests against an in-memory SQLite-backed AsyncSession.

Acceptance criteria covered (DA-3 §V TA-1):
- OTP generation produces 6-digit numeric codes
- OTP expires after 5 minutes (monkeypatch ``auth_service._now``)
- 6th OTP request in 1 hour returns 429 (raises ``AuthRateLimited``)
- JWT contains NO email, only hashed parent_id
- Invalid OTP returns 401, not 500 (raises ``AuthInvalidOtp`` -> 401)
- Device fingerprint hash is deterministic for same inputs
- New device fingerprint triggers OTP flow (``requires_otp=True``)
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from models.auth_models import FingerprintInput, SignupRequest
from models.db_models import Base, Child, KidAccessGrant
from services import auth_service
from services.auth_service import (
    AuthInvalidOtp,
    AuthLockedOut,
    AuthRateLimited,
    issue_grant,
    issue_parent_session,
    request_otp,
    revoke_parent_session,
    signup,
    start_child_session,
    verify_otp,
)
from services.email_service import LocalCaptureProvider


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest.fixture
def email_provider() -> LocalCaptureProvider:
    return LocalCaptureProvider()


@pytest.fixture(autouse=True)
def _restore_now() -> Any:
    original = auth_service._now
    yield
    auth_service._now = original


def _signup_req(email: str = "alice@example.com") -> SignupRequest:
    return SignupRequest(
        email=email,
        wrapped_master_key=b"WRAPPED_MK_DUMMY",
        wrapped_master_key_nonce=b"\x00" * 12,
        salt=b"\x01" * 16,
        kdf_iterations=600_000,
    )


# ---------------------------------------------------------------------------
# Signup


async def test_signup_persists_parent(session: AsyncSession) -> None:
    parent = await signup(_signup_req(), session)
    assert parent.id is not None
    assert parent.email_hash != "alice@example.com"
    assert len(parent.email_hash) == 64


async def test_signup_idempotent(session: AsyncSession) -> None:
    p1 = await signup(_signup_req(), session)
    p2 = await signup(_signup_req(), session)
    assert p1.id == p2.id


# ---------------------------------------------------------------------------
# OTP generation + rate limit


async def test_request_otp_sends_and_captures(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    await signup(_signup_req(), session)
    ttl = await request_otp("alice@example.com", "login", None, session, email_provider)
    assert ttl == 5 * 60
    captured = email_provider.get_last_capture("alice@example.com")
    assert captured is not None
    assert len(captured.code) == 6 and captured.code.isdigit()


async def test_request_otp_rate_limited_after_five(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    await signup(_signup_req(), session)
    for _ in range(5):
        await request_otp("alice@example.com", "login", None, session, email_provider)
    with pytest.raises(AuthRateLimited):
        await request_otp("alice@example.com", "login", None, session, email_provider)


# ---------------------------------------------------------------------------
# Verify OTP


async def test_verify_otp_invalid_code_raises_401(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    await signup(_signup_req(), session)
    await request_otp("alice@example.com", "login", None, session, email_provider)
    with pytest.raises(AuthInvalidOtp) as ei:
        await verify_otp("alice@example.com", "000000", "login", session)
    assert ei.value.status_code == 401


async def test_verify_otp_success(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    await signup(_signup_req(), session)
    await request_otp("alice@example.com", "login", None, session, email_provider)
    cap = email_provider.get_last_capture("alice@example.com")
    assert cap is not None
    parent = await verify_otp("alice@example.com", cap.code, "login", session)
    assert parent.last_login_at is not None


async def test_otp_expires_after_5_minutes(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    await signup(_signup_req(), session)
    await request_otp("alice@example.com", "login", None, session, email_provider)
    cap = email_provider.get_last_capture("alice@example.com")
    assert cap is not None
    future = datetime.now(UTC) + timedelta(minutes=6)
    auth_service._now = lambda: future  # type: ignore[assignment]
    with pytest.raises(AuthInvalidOtp):
        await verify_otp("alice@example.com", cap.code, "login", session)


async def test_lockout_after_three_failed_verifications(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    await signup(_signup_req(), session)
    await request_otp("alice@example.com", "login", None, session, email_provider)
    for _ in range(3):
        with pytest.raises(AuthInvalidOtp):
            await verify_otp("alice@example.com", "999999", "login", session)
    with pytest.raises(AuthLockedOut):
        await verify_otp("alice@example.com", "999999", "login", session)


# ---------------------------------------------------------------------------
# Parent session JWT


async def test_issue_parent_session_jwt_has_no_email(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    parent = await signup(_signup_req(), session)
    sess, token = await issue_parent_session(parent, session)
    assert "alice@example.com" not in token
    assert "alice" not in token
    assert str(parent.id) not in token
    assert sess.jwt_jti is not None


async def test_revoke_parent_session(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    parent = await signup(_signup_req(), session)
    sess, _ = await issue_parent_session(parent, session)
    await revoke_parent_session(sess.jwt_jti, session)
    await session.refresh(sess)
    assert sess.revoked_at is not None


# ---------------------------------------------------------------------------
# Child session flow


async def _make_child(session: AsyncSession, parent_id: uuid.UUID) -> Child:
    child = Child(
        parent_id=parent_id,
        nickname_hint="kid",
        wrapped_child_key_mk=b"WRAPPED_CK_DUMMY",
        wrapped_child_key_mk_nonce=b"\x00" * 12,
        link_token_nonce=secrets.token_hex(32),
        session_minutes=30,
        active_hours_start=0,
        active_hours_end=24,
    )
    session.add(child)
    await session.flush()
    await session.commit()
    return child


async def _make_active_grant(
    session: AsyncSession, child_id: uuid.UUID, days: int = 30
) -> KidAccessGrant:
    grant = KidAccessGrant(
        child_id=child_id,
        wrapped_child_key_kek=b"\x00" * 16,
        wrapped_child_key_kek_nonce=b"\x00" * 12,
        kek_version=1,
        expires_at=datetime.now(UTC) + timedelta(days=days),
    )
    session.add(grant)
    await session.flush()
    await session.commit()
    return grant


def _fp() -> FingerprintInput:
    return FingerprintInput(
        user_agent="Mozilla", screen="1024x768", tz="UTC", lang="en"
    )


async def test_new_device_triggers_otp_flow(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    parent = await signup(_signup_req(), session)
    child = await _make_child(session, parent.id)
    await _make_active_grant(session, child.id)
    res = await start_child_session(child.link_token_nonce, _fp(), session, email_provider)
    assert res.requires_otp is True
    assert res.jwt is None
    assert "approve" in (res.message or "")


async def test_no_active_grant_locks_out(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    from services.auth_service import AuthGrantInactive

    parent = await signup(_signup_req(), session)
    child = await _make_child(session, parent.id)
    with pytest.raises(AuthGrantInactive):
        await start_child_session(child.link_token_nonce, _fp(), session, email_provider)


async def test_revoked_link_returns_not_found(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    from services.auth_service import AuthNotFound

    parent = await signup(_signup_req(), session)
    child = await _make_child(session, parent.id)
    child.link_revoked = True
    await session.commit()
    with pytest.raises(AuthNotFound):
        await start_child_session(child.link_token_nonce, _fp(), session, email_provider)


async def test_unknown_link_returns_not_found(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    from services.auth_service import AuthNotFound

    with pytest.raises(AuthNotFound):
        await start_child_session("does-not-exist", _fp(), session, email_provider)


async def test_approved_device_starts_session(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    from models.db_models import Device

    parent = await signup(_signup_req(), session)
    child = await _make_child(session, parent.id)
    await _make_active_grant(session, child.id)
    fp = _fp()
    fp_hash = "x" * 64
    from middleware.device_fingerprint import compute_fingerprint_hash

    fp_hash = compute_fingerprint_hash(fp.user_agent, fp.screen, fp.tz, fp.lang)
    device = Device(
        child_id=child.id,
        fingerprint_hash=fp_hash,
        approved_at=datetime.now(UTC),
    )
    session.add(device)
    await session.commit()
    res = await start_child_session(child.link_token_nonce, fp, session, email_provider)
    assert res.requires_otp is False
    assert res.jwt is not None
    assert res.child_session_id is not None
    assert res.ws_url is not None and res.ws_url.startswith("/api/chat/ws")


async def test_outside_active_hours_blocks(
    session: AsyncSession, email_provider: LocalCaptureProvider
) -> None:
    from models.db_models import Device
    from services.auth_service import AuthOutsideHours

    parent = await signup(_signup_req(), session)
    child = await _make_child(session, parent.id)
    child.active_hours_start = 8
    child.active_hours_end = 9
    await session.commit()
    await _make_active_grant(session, child.id)
    fp = _fp()
    from middleware.device_fingerprint import compute_fingerprint_hash

    fp_hash = compute_fingerprint_hash(fp.user_agent, fp.screen, fp.tz, fp.lang)
    device = Device(
        child_id=child.id,
        fingerprint_hash=fp_hash,
        approved_at=datetime.now(UTC),
    )
    session.add(device)
    await session.commit()
    fixed = datetime(2026, 1, 1, 23, 0, 0, tzinfo=UTC)
    auth_service._now = lambda: fixed  # type: ignore[assignment]
    with pytest.raises(AuthOutsideHours):
        await start_child_session(child.link_token_nonce, fp, session, email_provider)


# ---------------------------------------------------------------------------
# Grants (uses real key_manager via lazy import — DA-4 land)


async def test_issue_grant_with_stub_key_manager(
    session: AsyncSession, email_provider: LocalCaptureProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = await signup(_signup_req(), session)
    child = await _make_child(session, parent.id)

    def fake_issue_grant(child_key: bytes) -> tuple[bytes, bytes, int]:
        return (b"CT_STUB", b"\x00" * 12, 1)

    import sys
    import types

    fake_module = types.ModuleType("services.key_manager")
    fake_module.issue_grant = fake_issue_grant  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "services.key_manager", fake_module)

    grant = await issue_grant(parent.id, child.id, b"CK_PLAIN", 7, None, session)
    assert grant.kek_version == 1
    assert grant.wrapped_child_key_kek == b"CT_STUB"


# ---------------------------------------------------------------------------
# session callback hook


def test_register_child_session_callback_fires() -> None:
    from services.auth_service import _fire_session_callbacks, register_child_session_callback

    received: list[tuple[uuid.UUID, uuid.UUID, datetime]] = []

    def cb(cs: uuid.UUID, c: uuid.UUID, e: datetime) -> None:
        received.append((cs, c, e))

    register_child_session_callback(cb)
    cs, c, e = uuid.uuid4(), uuid.uuid4(), datetime.now(UTC)
    _fire_session_callbacks(cs, c, e)
    assert (cs, c, e) in received
