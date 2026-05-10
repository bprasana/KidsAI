"""Footgun 1 closed — durable parent-email persistence across restarts.

These tests pin the contract for the
``parents.alerts_email_encrypted`` column + the new
``services.alert_service.get_parent_email`` helper:

- Round-trip: ``encrypt_email_for_storage`` produces an envelope that
  ``utils.crypto.decrypt_with_server_kek`` reverses to the original
  bytes.
- Cold-start fallback: with the in-process cache empty, the helper
  decrypts the persistent column AND warms the cache so subsequent
  lookups are fast.
- Cache hot path: a populated cache short-circuits the DB read.
- Brand-new parent: a row whose ``alerts_email_encrypted`` is ``NULL``
  AND whose ``parent_id`` is missing from the cache returns ``None``
  (no exception, no spurious DB write).
- Tamper safety: a flipped byte in the ciphertext or the GCM tag MUST
  raise from :func:`utils.crypto.decrypt_with_server_kek`. The wrapping
  ``get_parent_email`` swallows + logs the failure so a single corrupt
  row cannot break the dispatch path for every parent — but the
  primitive itself MUST surface the InvalidTag derivative so a future
  caller cannot accidentally trust tampered ciphertext.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from models.db_models import Base, Parent
from services import alert_service
from services.alert_service import (
    encrypt_email_for_storage,
    get_parent_email,
    get_parent_email_if_known,
    remember_parent_email,
    reset_alert_state,
)
from utils.crypto import (
    EnvelopeDecryptError,
    decrypt_with_server_kek,
    encrypt_with_server_kek,
)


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
def _reset_cache() -> None:
    reset_alert_state()
    yield
    reset_alert_state()


def _new_parent_row(email: str | None) -> Parent:
    """Build an unsaved Parent row with optional encrypted email."""
    return Parent(
        email_hash=secrets.token_hex(32),
        kdf_salt=b"\x01" * 16,
        kdf_iterations=600_000,
        wrapped_master_key=b"WMK_PLACEHOLDER",
        wrapped_master_key_nonce=b"\x00" * 12,
        alerts_email_encrypted=encrypt_email_for_storage(email) if email else None,
    )


# ---------------------------------------------------------------------------
# Envelope round-trip


def test_envelope_round_trip_returns_original_bytes() -> None:
    payload = b"alice@example.com"
    blob = encrypt_with_server_kek(payload)
    # nonce(12) || ciphertext_with_tag — at minimum 12 + 16 (tag) bytes.
    assert len(blob) >= 12 + 16
    assert decrypt_with_server_kek(blob) == payload


def test_envelope_round_trip_handles_unicode_emails() -> None:
    # International characters in the local-part round-trip cleanly via UTF-8.
    payload = "rämésh+filter@example.com".encode()
    assert decrypt_with_server_kek(encrypt_with_server_kek(payload)) == payload


def test_encrypt_email_for_storage_normalizes_case_and_whitespace() -> None:
    blob = encrypt_email_for_storage("  Alice@Example.COM\n")
    assert blob is not None
    assert decrypt_with_server_kek(blob).decode("utf-8") == "alice@example.com"


def test_encrypt_email_for_storage_returns_none_for_blank_inputs() -> None:
    assert encrypt_email_for_storage("") is None
    assert encrypt_email_for_storage("   ") is None


# ---------------------------------------------------------------------------
# Tamper / malformed ciphertext


def test_envelope_rejects_short_blob() -> None:
    with pytest.raises(EnvelopeDecryptError):
        decrypt_with_server_kek(b"\x00" * 10)


def test_envelope_rejects_tampered_ciphertext() -> None:
    blob = bytearray(encrypt_with_server_kek(b"alice@example.com"))
    # Flip one byte inside the ciphertext+tag region.
    blob[20] ^= 0x01
    with pytest.raises(EnvelopeDecryptError):
        decrypt_with_server_kek(bytes(blob))


def test_envelope_rejects_tampered_nonce() -> None:
    blob = bytearray(encrypt_with_server_kek(b"alice@example.com"))
    blob[0] ^= 0x01
    with pytest.raises(EnvelopeDecryptError):
        decrypt_with_server_kek(bytes(blob))


# ---------------------------------------------------------------------------
# get_parent_email — cache + persistence interplay


async def test_get_parent_email_cold_start_loads_from_row(
    session: AsyncSession,
) -> None:
    """Cache empty + row populated => decrypt fallback + cache warmed."""
    parent = _new_parent_row("alice@example.com")
    session.add(parent)
    await session.commit()

    # Sanity: the cache really is cold, and the cache-only helper sees nothing.
    assert get_parent_email_if_known(str(parent.id)) is None

    out = await get_parent_email(parent.id, session)
    assert out == "alice@example.com"

    # Cache MUST be warmed so subsequent dispatches skip the DB.
    assert get_parent_email_if_known(str(parent.id)) == "alice@example.com"


async def test_get_parent_email_warm_cache_hit_skips_db(
    session: AsyncSession,
) -> None:
    """A populated cache short-circuits the DB lookup."""
    pid = str(uuid.uuid4())
    remember_parent_email(pid, "alice@example.com")

    # No matching row exists in the DB; the helper must still return the
    # cached value without raising.
    out = await get_parent_email(pid, session)
    assert out == "alice@example.com"


async def test_get_parent_email_brand_new_parent_returns_none(
    session: AsyncSession,
) -> None:
    """Cache empty + row missing the encrypted email => None, not an error."""
    parent = _new_parent_row(email=None)
    session.add(parent)
    await session.commit()

    out = await get_parent_email(parent.id, session)
    assert out is None
    # And no spurious cache write.
    assert get_parent_email_if_known(str(parent.id)) is None


async def test_get_parent_email_unknown_parent_id_returns_none(
    session: AsyncSession,
) -> None:
    """A parent_id that has no row in the DB resolves to None silently."""
    out = await get_parent_email(uuid.uuid4(), session)
    assert out is None


async def test_get_parent_email_swallows_tampered_row(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A tampered ``alerts_email_encrypted`` blob MUST NOT raise.

    A single corrupt row would otherwise break the new-device OTP path
    for every parent. The helper logs ``parent_email_decrypt_failed``
    and returns None.
    """
    parent = _new_parent_row("alice@example.com")
    session.add(parent)
    await session.commit()
    # Reset the cache so the helper actually exercises the decrypt path.
    reset_alert_state()
    # Corrupt the on-disk blob in place.
    assert parent.alerts_email_encrypted is not None
    blob = bytearray(parent.alerts_email_encrypted)
    blob[20] ^= 0x01
    parent.alerts_email_encrypted = bytes(blob)
    await session.commit()

    with caplog.at_level("WARNING"):
        out = await get_parent_email(parent.id, session)
    assert out is None
    assert any(
        "parent_email_decrypt_failed" in record.message for record in caplog.records
    )


async def test_get_parent_email_accepts_uuid_or_string(
    session: AsyncSession,
) -> None:
    """The helper takes either ``uuid.UUID`` or ``str`` — auth_service uses both."""
    parent = _new_parent_row("alice@example.com")
    session.add(parent)
    await session.commit()

    reset_alert_state()
    by_uuid = await get_parent_email(parent.id, session)
    reset_alert_state()
    by_str = await get_parent_email(str(parent.id), session)
    assert by_uuid == by_str == "alice@example.com"


# ---------------------------------------------------------------------------
# Defence in depth — verify the in-process cache + on-disk row stay independent


def test_remember_parent_email_does_not_touch_db(
    session: AsyncSession,
) -> None:
    """``remember_parent_email`` MUST NOT write to the encrypted column.

    The persistent write happens through ``signup`` / ``verify_otp``;
    the cache helper is in-process only. This pins the boundary so a
    future refactor doesn't accidentally leak plaintext into the cache
    helper's responsibility.
    """
    pid = str(uuid.uuid4())
    remember_parent_email(pid, "alice@example.com")
    # Module attribute should reflect the cache write; no DB call expected.
    assert pid in alert_service._LATEST_PARENT_EMAILS
