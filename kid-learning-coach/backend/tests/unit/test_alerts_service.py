"""Unit tests for :mod:`services.alerts_service`.

Covers the pure compute path against an in-memory SQLite database. The
HTTP shape is exercised separately in
``tests/integration/test_dashboard_alerts_route.py``.

Pinned behaviours
-----------------
- Empty list when the parent has zero pending challenges.
- One alert per fresh ``new_device`` challenge with a live device row.
- Expired / consumed challenges are excluded.
- A challenge whose ``context_json["child_id_hash"]`` doesn't match any
  of THIS parent's children must NOT leak (ownership defence in depth).
- A challenge whose pending device row was deleted is dropped silently
  (we never want a 500 on a poll).
- ``parent_email_hint`` is masked when known and ``None`` when unknown.
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from models.db_models import (
    Base,
    Child,
    Device,
    OtpChallenge,
    Parent,
)
from services import alert_service as legacy_alert_module
from services import alerts_service
from services.alerts_service import compute_pending_alerts
from utils.logger import hash_id


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest.fixture(autouse=True)
def _reset_email_cache() -> None:
    """Each test starts with an empty parent-email cache."""
    legacy_alert_module.reset_alert_state()
    yield
    legacy_alert_module.reset_alert_state()


def _make_parent(suffix: str = "a") -> Parent:
    return Parent(
        email_hash=suffix * 64,
        kdf_salt=b"\x01" * 16,
        kdf_iterations=600_000,
        wrapped_master_key=b"WMK",
        wrapped_master_key_nonce=b"\x00" * 12,
    )


def _make_child(parent: Parent, nickname: str | None = "Buddy") -> Child:
    return Child(
        parent_id=parent.id,
        nickname_hint=nickname,
        wrapped_child_key_mk=b"WCK",
        wrapped_child_key_mk_nonce=b"\x00" * 12,
        link_token_nonce=secrets.token_hex(32),
        session_minutes=30,
        active_hours_start=0,
        active_hours_end=24,
    )


def _make_device(child: Child, fp: str | None = None) -> Device:
    return Device(
        child_id=child.id,
        fingerprint_hash=fp or ("f" * 64),
    )


def _make_new_device_challenge(
    parent: Parent,
    child: Child,
    device: Device,
    *,
    created_at: datetime | None = None,
    expires_at: datetime | None = None,
    consumed_at: datetime | None = None,
) -> OtpChallenge:
    now = datetime.now(UTC)
    return OtpChallenge(
        parent_id=parent.id,
        purpose="new_device",
        code_hash="h" * 64,
        attempts=0,
        created_at=created_at or now,
        expires_at=expires_at or (now + timedelta(minutes=5)),
        consumed_at=consumed_at,
        context_json={
            "pending_device_id": str(device.id),
            "child_id_hash": hash_id(str(child.id)),
        },
    )


# ---------------------------------------------------------------------------


async def test_returns_empty_list_when_no_challenges(
    session: AsyncSession,
) -> None:
    parent = _make_parent()
    session.add(parent)
    await session.flush()
    child = _make_child(parent)
    session.add(child)
    await session.commit()

    out = await compute_pending_alerts(session, parent, [child])
    assert out == []


async def test_returns_alert_for_fresh_new_device_challenge(
    session: AsyncSession,
) -> None:
    parent = _make_parent()
    session.add(parent)
    await session.flush()
    child = _make_child(parent, nickname="Buddy")
    session.add(child)
    await session.flush()
    device = _make_device(child, fp="a" * 64)
    session.add(device)
    await session.flush()
    session.add(_make_new_device_challenge(parent, child, device))
    await session.commit()

    out = await compute_pending_alerts(session, parent, [child])
    assert len(out) == 1
    alert = out[0]
    assert alert["kind"] == "new_device"
    assert alert["child_id"] == str(child.id)
    assert alert["child_nickname_hint"] == "Buddy"
    assert alert["device_id_hash"] == "a" * 64
    assert isinstance(alert["otp_sent_at"], datetime)
    # Email cache empty in this test → hint must be None, not the raw addr.
    assert alert["parent_email_hint"] is None


async def test_ignores_expired_and_consumed_challenges(
    session: AsyncSession,
) -> None:
    parent = _make_parent()
    session.add(parent)
    await session.flush()
    child = _make_child(parent)
    session.add(child)
    await session.flush()
    device = _make_device(child)
    session.add(device)
    await session.flush()

    now = datetime.now(UTC)
    # Expired
    session.add(
        _make_new_device_challenge(
            parent, child, device,
            created_at=now - timedelta(minutes=30),
            expires_at=now - timedelta(minutes=1),
        )
    )
    # Consumed
    session.add(
        _make_new_device_challenge(
            parent, child, device,
            created_at=now - timedelta(minutes=2),
            expires_at=now + timedelta(minutes=3),
            consumed_at=now - timedelta(minutes=1),
        )
    )
    await session.commit()

    out = await compute_pending_alerts(session, parent, [child])
    assert out == []


async def test_does_not_leak_cross_parent_challenges(
    session: AsyncSession,
) -> None:
    """A pending challenge belonging to a different parent's child must not
    appear in this parent's alerts list — even if both rows live in the
    same DB. This is the ownership defence-in-depth check."""
    me = _make_parent("a")
    other = _make_parent("b")
    session.add_all([me, other])
    await session.flush()

    my_child = _make_child(me)
    their_child = _make_child(other)
    session.add_all([my_child, their_child])
    await session.flush()

    my_device = _make_device(my_child, fp="1" * 64)
    their_device = _make_device(their_child, fp="2" * 64)
    session.add_all([my_device, their_device])
    await session.flush()

    # Mine — should appear.
    session.add(_make_new_device_challenge(me, my_child, my_device))
    # Theirs — must NOT appear in my list.
    session.add(_make_new_device_challenge(other, their_child, their_device))
    await session.commit()

    out_me = await compute_pending_alerts(session, me, [my_child])
    assert len(out_me) == 1
    assert out_me[0]["child_id"] == str(my_child.id)
    assert out_me[0]["device_id_hash"] == "1" * 64

    out_them = await compute_pending_alerts(session, other, [their_child])
    assert len(out_them) == 1
    assert out_them[0]["child_id"] == str(their_child.id)


async def test_drops_alert_when_pending_device_row_missing(
    session: AsyncSession,
) -> None:
    parent = _make_parent()
    session.add(parent)
    await session.flush()
    child = _make_child(parent)
    session.add(child)
    await session.flush()
    device = _make_device(child)
    session.add(device)
    await session.flush()

    challenge = _make_new_device_challenge(parent, child, device)
    session.add(challenge)
    await session.flush()

    # Delete the device after the challenge was minted.
    await session.delete(device)
    await session.commit()

    out = await compute_pending_alerts(session, parent, [child])
    assert out == []


async def test_drops_challenges_with_unknown_child_hash(
    session: AsyncSession,
) -> None:
    """A row whose context_json['child_id_hash'] doesn't match any of the
    parent's children must be skipped (defence-in-depth)."""
    parent = _make_parent()
    session.add(parent)
    await session.flush()
    child = _make_child(parent)
    session.add(child)
    await session.flush()
    device = _make_device(child)
    session.add(device)
    await session.flush()

    bogus = _make_new_device_challenge(parent, child, device)
    bogus.context_json = {
        "pending_device_id": str(device.id),
        "child_id_hash": "deadbeef" * 8,  # not a real child of this parent
    }
    session.add(bogus)
    await session.commit()

    out = await compute_pending_alerts(session, parent, [child])
    assert out == []


async def test_parent_email_hint_masked_when_known(
    session: AsyncSession,
) -> None:
    parent = _make_parent()
    session.add(parent)
    await session.flush()
    child = _make_child(parent)
    session.add(child)
    await session.flush()
    device = _make_device(child)
    session.add(device)
    await session.flush()
    session.add(_make_new_device_challenge(parent, child, device))
    await session.commit()

    legacy_alert_module.remember_parent_email(str(parent.id), "ramesh@gmail.com")

    out = await compute_pending_alerts(session, parent, [child])
    assert len(out) == 1
    assert out[0]["parent_email_hint"] == "ram***@gmail.com"


async def test_parent_email_hint_short_local_part_masked_safely(
    session: AsyncSession,
) -> None:
    """Short local parts (<=3 chars) leak only the first character."""
    parent = _make_parent()
    session.add(parent)
    await session.flush()
    child = _make_child(parent)
    session.add(child)
    await session.flush()
    device = _make_device(child)
    session.add(device)
    await session.flush()
    session.add(_make_new_device_challenge(parent, child, device))
    await session.commit()

    legacy_alert_module.remember_parent_email(str(parent.id), "ab@x.io")

    out = await compute_pending_alerts(session, parent, [child])
    assert len(out) == 1
    assert out[0]["parent_email_hint"] == "a***@x.io"


async def test_parent_email_hint_null_when_unknown(
    session: AsyncSession,
) -> None:
    parent = _make_parent()
    session.add(parent)
    await session.flush()
    child = _make_child(parent)
    session.add(child)
    await session.flush()
    device = _make_device(child)
    session.add(device)
    await session.flush()
    session.add(_make_new_device_challenge(parent, child, device))
    await session.commit()

    out = await compute_pending_alerts(session, parent, [child])
    assert len(out) == 1
    assert out[0]["parent_email_hint"] is None


async def test_alerts_capped_at_limit(
    session: AsyncSession,
) -> None:
    parent = _make_parent()
    session.add(parent)
    await session.flush()
    child = _make_child(parent)
    session.add(child)
    await session.flush()
    device = _make_device(child)
    session.add(device)
    await session.flush()

    # Mint more rows than the cap; all unique pending_device_ids by reusing
    # the same device row (the wire dedupe key is fingerprint_hash, which
    # is fine — we just want to confirm we never emit more than the cap).
    now = datetime.now(UTC)
    for i in range(alerts_service.ALERT_LIMIT + 5):
        session.add(
            _make_new_device_challenge(
                parent, child, device,
                created_at=now - timedelta(seconds=i),
                expires_at=now + timedelta(minutes=5),
            )
        )
    await session.commit()

    out = await compute_pending_alerts(session, parent, [child])
    assert len(out) == alerts_service.ALERT_LIMIT


async def test_alerts_ordered_most_recent_first(
    session: AsyncSession,
) -> None:
    parent = _make_parent()
    session.add(parent)
    await session.flush()
    child = _make_child(parent)
    session.add(child)
    await session.flush()
    device = _make_device(child)
    session.add(device)
    await session.flush()

    now = datetime.now(UTC)
    older = _make_new_device_challenge(
        parent, child, device,
        created_at=now - timedelta(minutes=2),
        expires_at=now + timedelta(minutes=3),
    )
    newer = _make_new_device_challenge(
        parent, child, device,
        created_at=now - timedelta(seconds=10),
        expires_at=now + timedelta(minutes=4),
    )
    session.add_all([older, newer])
    await session.commit()

    out = await compute_pending_alerts(session, parent, [child])
    assert len(out) == 2
    assert out[0]["otp_sent_at"] >= out[1]["otp_sent_at"]


def test_mask_email_hint_handles_garbage() -> None:
    from services.alerts_service import _mask_email_hint

    assert _mask_email_hint(None) is None
    assert _mask_email_hint("") is None
    assert _mask_email_hint("no-at-sign") is None
    assert _mask_email_hint("@nodomain") is None
    assert _mask_email_hint("nolocal@") is None
    assert _mask_email_hint("foo@bar.com") == "foo***@bar.com"
    assert _mask_email_hint("longerlocal@bar.com") == "lon***@bar.com"
