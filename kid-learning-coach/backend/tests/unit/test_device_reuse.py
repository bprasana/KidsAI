"""Phase 9.1 — Task A regression: same fingerprint MUST skip OTP path.

Pre-Phase 9.1 every kid-tab POST to /api/auth/child-session triggered a
new-device OTP even when the device row was already approved. Root cause
in the chat history was the React 18 Strict Mode double-mount + the kid
tab's polling, not :func:`auth_service.start_child_session` itself —
this test pins the contract that once a Device row is approved,
:func:`start_child_session` skips the OTP path on every subsequent call
for the SAME ``(child_id, fingerprint)``.

It also covers the new ``stable_device_id`` cookie: the same browser with
a slightly drifted UA still hashes to the same Device row when the
cookie is preserved.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from middleware.device_fingerprint import compute_fingerprint_hash
from models.auth_models import FingerprintInput, SignupRequest
from models.db_models import Base, Child, Device, KidAccessGrant
from services.auth_service import (
    signup,
    start_child_session,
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


def _signup_req() -> SignupRequest:
    return SignupRequest(
        email="alice@example.com",
        wrapped_master_key=b"WMK",
        wrapped_master_key_nonce=b"\x00" * 12,
        salt=b"\x01" * 16,
        kdf_iterations=600_000,
    )


def _fp() -> FingerprintInput:
    return FingerprintInput(
        user_agent="Mozilla/5.0", screen="1024x768", tz="UTC", lang="en"
    )


async def _make_child_with_grant(
    db: AsyncSession, parent_id: uuid.UUID
) -> Child:
    child = Child(
        parent_id=parent_id,
        nickname_hint="kid",
        wrapped_child_key_mk=b"WCK",
        wrapped_child_key_mk_nonce=b"\x00" * 12,
        link_token_nonce=secrets.token_hex(32),
        session_minutes=30,
        active_hours_start=0,
        active_hours_end=24,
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
    await db.commit()
    return child


# ---------------------------------------------------------------------------


async def test_approved_device_second_call_skips_otp(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once approved_at is set, every subsequent call MUST skip OTP."""
    parent = await signup(_signup_req(), session)
    child = await _make_child_with_grant(session, parent.id)
    fp = _fp()

    fp_hash = compute_fingerprint_hash(fp.user_agent, fp.screen, fp.tz, fp.lang)
    device = Device(
        child_id=child.id,
        fingerprint_hash=fp_hash,
        approved_at=datetime.now(UTC),
    )
    session.add(device)
    await session.commit()

    # Stub the orchestrator's _open_active_grant_ck so _create_child_session
    # doesn't crash trying to unwrap the dummy grant.
    from services import key_manager as _km

    monkeypatch.setattr(_km, "open_grant", lambda *_, **__: b"\x00" * 32)

    provider = LocalCaptureProvider()
    res1 = await start_child_session(
        child.link_token_nonce, fp, session, provider
    )
    assert res1.requires_otp is False
    assert res1.jwt is not None

    # Second call (simulates kid-tab polling / Strict Mode double-mount /
    # fresh page load) MUST also skip OTP.
    res2 = await start_child_session(
        child.link_token_nonce, fp, session, provider
    )
    assert res2.requires_otp is False
    assert res2.jwt is not None

    # And NO new OTP rows should have been created.
    captures = provider.get_last_capture("alice@example.com")
    assert captures is None


async def test_stable_device_id_collapses_drifted_ua_to_same_device(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same browser, Chrome auto-update bumped the UA — stable_id keeps it."""
    parent = await signup(_signup_req(), session)
    child = await _make_child_with_grant(session, parent.id)

    fp_orig = FingerprintInput(
        user_agent="Mozilla/5.0 (build A)", screen="1440x900", tz="UTC", lang="en"
    )
    fp_drifted = FingerprintInput(
        user_agent="Mozilla/5.0 (build B)",
        screen="1440x900", tz="UTC", lang="en",
    )
    stable_id = "stable-cookie-value"

    # Approve via the original fingerprint+stable_id combination.
    fp_hash = compute_fingerprint_hash(
        fp_orig.user_agent, fp_orig.screen, fp_orig.tz, fp_orig.lang,
        stable_id=stable_id,
    )
    device = Device(
        child_id=child.id,
        fingerprint_hash=fp_hash,
        approved_at=datetime.now(UTC),
    )
    session.add(device)
    await session.commit()

    from services import key_manager as _km
    monkeypatch.setattr(_km, "open_grant", lambda *_, **__: b"\x00" * 32)

    provider = LocalCaptureProvider()
    # Drifted UA but SAME stable_id -> SAME hash -> reused device, no OTP.
    res = await start_child_session(
        child.link_token_nonce, fp_drifted, session, provider,
        stable_device_id=stable_id,
    )
    assert res.requires_otp is False
    assert res.jwt is not None


async def test_no_stable_id_drifted_ua_still_treated_as_new_device(
    session: AsyncSession,
) -> None:
    """No cookie -> drifted UA does NOT match -> OTP path (correct, not a regression)."""
    parent = await signup(_signup_req(), session)
    child = await _make_child_with_grant(session, parent.id)

    fp_orig = FingerprintInput(
        user_agent="Mozilla/5.0 (build A)", screen="1440x900", tz="UTC", lang="en"
    )
    fp_orig_hash = compute_fingerprint_hash(
        fp_orig.user_agent, fp_orig.screen, fp_orig.tz, fp_orig.lang
    )
    device = Device(
        child_id=child.id,
        fingerprint_hash=fp_orig_hash,
        approved_at=datetime.now(UTC),
    )
    session.add(device)
    await session.commit()

    fp_drifted = FingerprintInput(
        user_agent="Mozilla/5.0 (build B)", screen="1440x900", tz="UTC", lang="en"
    )
    provider = LocalCaptureProvider()
    res = await start_child_session(
        child.link_token_nonce, fp_drifted, session, provider
    )
    assert res.requires_otp is True
