"""Phase 9.1 — Task F: per-purpose OTP rate-limit bucketing.

Pre-Phase 9.1 a single counter applied across all purposes for a given
parent: 5 OTPs/hour total. A burst of ``new_device`` polls (worst case
when the dedupe in ``_request_new_device_otp`` doesn't catch every poll
yet) would block ``parent_login`` for up to an hour. This test pins the
new bucketing rules:

- 10/hour for ``new_device``
- 5/hour for ``login`` and ``passphrase_reset``
- A flood of ``new_device`` OTPs MUST NOT block a real ``login`` OTP.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from models.auth_models import SignupRequest
from models.db_models import Base
from services.auth_service import (
    AuthRateLimited,
    OTP_RATE_LIMITS,
    request_otp,
    signup,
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


def _signup_req(email: str = "alice@example.com") -> SignupRequest:
    return SignupRequest(
        email=email,
        wrapped_master_key=b"WRAPPED_MK_DUMMY",
        wrapped_master_key_nonce=b"\x00" * 12,
        salt=b"\x01" * 16,
        kdf_iterations=600_000,
    )


# ---------------------------------------------------------------------------


def test_otp_rate_limits_constants_have_expected_values() -> None:
    """Document the policy: new_device > login so burst polls don't starve login."""
    assert OTP_RATE_LIMITS["new_device"] == 10
    assert OTP_RATE_LIMITS["login"] == 5
    assert OTP_RATE_LIMITS["passphrase_reset"] == 5


async def test_login_bucket_isolated_from_new_device_burst(
    session: AsyncSession,
) -> None:
    """Phase 8 lockout regression: ``new_device`` floods MUST NOT block ``login``."""
    provider = LocalCaptureProvider()
    await signup(_signup_req(), session)
    # Saturate the new_device bucket exactly to its ceiling (10).
    for _ in range(10):
        await request_otp(
            "alice@example.com", "new_device", None, session, provider
        )
    with pytest.raises(AuthRateLimited):
        await request_otp(
            "alice@example.com", "new_device", None, session, provider
        )
    # login bucket is still wide open — this MUST succeed.
    ttl = await request_otp(
        "alice@example.com", "login", None, session, provider
    )
    assert ttl > 0


async def test_login_bucket_caps_at_five(session: AsyncSession) -> None:
    provider = LocalCaptureProvider()
    await signup(_signup_req(), session)
    for _ in range(5):
        await request_otp(
            "alice@example.com", "login", None, session, provider
        )
    with pytest.raises(AuthRateLimited):
        await request_otp(
            "alice@example.com", "login", None, session, provider
        )


async def test_new_device_bucket_caps_at_ten(session: AsyncSession) -> None:
    provider = LocalCaptureProvider()
    await signup(_signup_req(), session)
    for _ in range(10):
        await request_otp(
            "alice@example.com", "new_device", None, session, provider
        )
    with pytest.raises(AuthRateLimited):
        await request_otp(
            "alice@example.com", "new_device", None, session, provider
        )
