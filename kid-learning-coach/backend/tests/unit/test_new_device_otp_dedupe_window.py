"""Phase 9.1 hot-fix — defence-in-depth dedupe window for new_device OTPs.

The primary dedupe in :func:`auth_service._request_new_device_otp` keys on
``pending_device_id``. That key is correct only as long as the kid tab
keeps hashing to the SAME ``devices`` row. The 9.1 cookie regression
proved that a stale assumption (frontend forgetting ``credentials:
'include'``, fingerprint-helper bug, etc.) is enough to mint a fresh
``devices`` row on every poll, which makes the pending_device_id key
differ on every call, which sends one ``new_device`` OTP per poll.

This test pins the second dedupe gate: even when each call has a brand
new ``pending_device_id``, requests for the SAME ``(parent, child)``
within the resend window MUST produce exactly one OTP challenge row.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from models.auth_models import FingerprintInput, SignupRequest
from models.db_models import (
    Base,
    Child,
    KidAccessGrant,
    OtpChallenge,
)
from services import auth_service
from services.auth_service import (
    NEW_DEVICE_OTP_RESEND_WINDOW_SECONDS,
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


def _fp(suffix: str) -> FingerprintInput:
    """Build fingerprints that hash to DIFFERENT rows so the legacy dedupe
    on ``pending_device_id`` cannot save us — only the new window dedupe
    on ``(parent, child)`` can."""
    return FingerprintInput(
        user_agent=f"Mozilla/5.0 ({suffix})",
        screen="1024x768",
        tz="UTC",
        lang="en",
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


async def _count_new_device_otps(db: AsyncSession) -> int:
    n = await db.scalar(
        select(func.count())
        .select_from(OtpChallenge)
        .where(OtpChallenge.purpose == "new_device")
    )
    return int(n or 0)


# ---------------------------------------------------------------------------


async def test_window_dedupe_collapses_distinct_devices_within_60s(
    session: AsyncSession,
) -> None:
    """Two pending_device_ids, same (parent, child), <60s -> ONE OTP only."""
    parent = await signup(_signup_req(), session)
    child = await _make_child_with_grant(session, parent.id)

    provider = LocalCaptureProvider()

    # First poll mints device A and OTP #1 — this is the legitimate first
    # new-device challenge.
    res1 = await start_child_session(
        child.link_token_nonce, _fp("build-A"), session, provider
    )
    assert res1.requires_otp is True
    assert await _count_new_device_otps(session) == 1

    # Second poll arrives moments later from a DIFFERENT fingerprint hash
    # (simulates the 9.1 regression: cookie missing, every poll mints a
    # fresh devices row). The pending_device_id key cannot match. The
    # new (parent, child) window dedupe MUST suppress the second OTP.
    res2 = await start_child_session(
        child.link_token_nonce, _fp("build-B"), session, provider
    )
    assert res2.requires_otp is True
    assert await _count_new_device_otps(session) == 1, (
        "window dedupe failed: a brand new pending_device_id "
        "minted a second OTP within the resend window"
    )

    # Third poll, again different fingerprint — still suppressed.
    res3 = await start_child_session(
        child.link_token_nonce, _fp("build-C"), session, provider
    )
    assert res3.requires_otp is True
    assert await _count_new_device_otps(session) == 1


async def test_window_dedupe_releases_after_window(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once the resend window elapses, a genuinely different device IS allowed."""
    parent = await signup(_signup_req(), session)
    child = await _make_child_with_grant(session, parent.id)

    provider = LocalCaptureProvider()

    res1 = await start_child_session(
        child.link_token_nonce, _fp("build-A"), session, provider
    )
    assert res1.requires_otp is True
    assert await _count_new_device_otps(session) == 1

    # Jump the service-side clock past the resend window so a new
    # ``(parent, child)`` request is no longer suppressed. We use
    # monkeypatch on ``auth_service._now`` because the module exposes
    # ``_now`` precisely for this kind of deterministic time travel.
    real_now = datetime.now(UTC)
    later = real_now + timedelta(
        seconds=NEW_DEVICE_OTP_RESEND_WINDOW_SECONDS + 5
    )
    monkeypatch.setattr(auth_service, "_now", lambda: later)

    res2 = await start_child_session(
        child.link_token_nonce, _fp("build-B"), session, provider
    )
    assert res2.requires_otp is True
    assert await _count_new_device_otps(session) == 2, (
        "window dedupe is too aggressive: a request well after the "
        "resend window was incorrectly suppressed"
    )


async def test_window_dedupe_does_not_cross_parents(
    session: AsyncSession,
) -> None:
    """Different parents MUST NOT dedupe each other's new_device OTPs."""
    parent_a = await signup(_signup_req(), session)
    parent_b_req = SignupRequest(
        email="bob@example.com",
        wrapped_master_key=b"WMK2",
        wrapped_master_key_nonce=b"\x00" * 12,
        salt=b"\x02" * 16,
        kdf_iterations=600_000,
    )
    parent_b = await signup(parent_b_req, session)

    child_a = await _make_child_with_grant(session, parent_a.id)
    child_b = await _make_child_with_grant(session, parent_b.id)

    provider = LocalCaptureProvider()
    await start_child_session(
        child_a.link_token_nonce, _fp("build-A"), session, provider
    )
    await start_child_session(
        child_b.link_token_nonce, _fp("build-A"), session, provider
    )

    # One OTP per parent — never collapsed across parents.
    assert await _count_new_device_otps(session) == 2
