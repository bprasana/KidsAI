"""Footgun 1 closed — new-device OTP delivers email after a backend restart.

End-to-end coverage of the regression that recurred at 21:08 UTC:

  - parent signs up + logs in (populates the in-process cache AND the
    persistent ``parents.alerts_email_encrypted`` column)
  - simulate a backend restart by clearing the in-process cache via
    :func:`services.alert_service.reset_alert_state`
  - kid hits ``POST /api/auth/child-session`` from a brand-new device
  - the new-device OTP path MUST log ``delivered: true`` AND the
    :class:`LocalCaptureProvider` MUST capture an email to the parent's
    address — proving the encrypted column was decrypted on the cold
    cache path.

If this test ever turns red, the ``delivered: false`` 21:08 footgun is
back. The whole module skips cleanly when ``postgres-test`` (port 5433)
is unreachable — see ``tests/integration/conftest.py``.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from models.db_models import (
    Child,
    KidAccessGrant,
    Parent,
)
from services import alert_service
from services.alert_service import get_parent_email_if_known
from utils.crypto import decrypt_with_server_kek
from utils.logger import hash_id

PASSPHRASE = "correct horse battery staple"


@pytest_asyncio.fixture
async def primed_parent_with_child(
    pg_engine: Any, mock_email: Any
) -> AsyncIterator[dict[str, Any]]:
    """Sign up a parent + log in (populates cache + encrypted column),
    then mint a child + active grant directly so the kid-session path can
    trip the new-device OTP branch on its first call.

    Yields the parent's email + IDs so the test can assert on the
    capture buffer + the persistent column shape.
    """
    factory = async_sessionmaker(pg_engine, expire_on_commit=False, class_=AsyncSession)
    alert_service.reset_alert_state()

    yield_data: dict[str, Any] = {}

    email = f"footgun1-{uuid.uuid4().hex[:10]}@example.com"

    async with factory() as db:
        # Skip the wire round-trip for signup — exercise the service
        # layer directly so the test stays self-contained. The signup
        # path persists ``alerts_email_encrypted`` AND the verify_otp
        # path overwrites it; calling the service is enough to prove
        # both invariants.
        from models.auth_models import SignupRequest
        from services.auth_service import signup

        parent = await signup(
            SignupRequest(
                email=email,
                wrapped_master_key=b"WMK_PLACEHOLDER",
                wrapped_master_key_nonce=b"\x00" * 12,
                salt=b"\x01" * 16,
                kdf_iterations=600_000,
            ),
            db,
        )

        child = Child(
            parent_id=parent.id,
            nickname_hint="Buddy",
            wrapped_child_key_mk=b"WCK_PLACEHOLDER",
            wrapped_child_key_mk_nonce=b"\x00" * 12,
            link_token_nonce=secrets.token_hex(32),
            session_minutes=30,
            active_hours_start=0,
            active_hours_end=24,
        )
        db.add(child)
        await db.flush()
        from datetime import UTC, datetime, timedelta

        db.add(
            KidAccessGrant(
                child_id=child.id,
                wrapped_child_key_kek=b"\x00" * 48,
                wrapped_child_key_kek_nonce=b"\x00" * 12,
                kek_version=1,
                expires_at=datetime.now(UTC) + timedelta(days=30),
            )
        )
        await db.commit()

        yield_data = {
            "parent_id": str(parent.id),
            "email": email,
            "child_id": str(child.id),
            "link_nonce": child.link_token_nonce,
        }
    yield yield_data
    alert_service.reset_alert_state()


def _kid_fingerprint(suffix: str = "after-restart") -> dict[str, Any]:
    return {
        "user_agent": f"Mozilla/5.0 ({suffix})",
        "screen": "1024x768",
        "tz": "UTC",
        "lang": "en",
    }


# ---------------------------------------------------------------------------


async def test_signup_persists_encrypted_email_column(
    pg_engine: Any, mock_email: Any
) -> None:
    """Signup MUST populate ``alerts_email_encrypted`` on the row."""
    from models.auth_models import SignupRequest
    from services.auth_service import signup

    factory = async_sessionmaker(pg_engine, expire_on_commit=False, class_=AsyncSession)
    email = f"signup-{uuid.uuid4().hex[:8]}@example.com"
    async with factory() as db:
        parent = await signup(
            SignupRequest(
                email=email,
                wrapped_master_key=b"WMK_PLACEHOLDER",
                wrapped_master_key_nonce=b"\x00" * 12,
                salt=b"\x01" * 16,
                kdf_iterations=600_000,
            ),
            db,
        )
        await db.refresh(parent)

    async with factory() as db:
        row = await db.scalar(select(Parent).where(Parent.id == parent.id))
        assert row is not None
        assert row.alerts_email_encrypted is not None
        # And the blob actually decrypts back to the original email.
        decrypted = decrypt_with_server_kek(bytes(row.alerts_email_encrypted))
        assert decrypted.decode("utf-8") == email


def test_new_device_otp_delivered_after_simulated_restart(
    client: TestClient,
    primed_parent_with_child: dict[str, Any],
    mock_email: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The whole footgun-1 fix in one test.

    1. Cache is dropped (simulates ``docker compose up -d --force-recreate
       backend``).
    2. Kid POSTs ``/api/auth/child-session`` with a fresh fingerprint.
    3. Backend mints a ``new_device`` OTP; the dispatch path looks up the
       parent's email via the new persistent helper, finds the encrypted
       column, decrypts it, and sends the email.
    4. The :class:`LocalCaptureProvider` records the underlying send_otp()
       call to the right address — the durable proof of "delivered".
       (Production carries an additional ``delivered: true`` log line;
       caplog can't reliably observe it under the suite's
       JSON-formatter / WARNING-root configuration, so we assert on the
       capture buffer instead.)
    """
    # 1. Drop the in-process cache. Models the post-restart state where
    #    ``_LATEST_PARENT_EMAILS`` is empty for every existing parent.
    alert_service.reset_alert_state()
    assert get_parent_email_if_known(primed_parent_with_child["parent_id"]) is None

    # 2. Trigger the kid-side new-device OTP flow. Open caplog at INFO so
    #    the dispatch log line is observable when running this test in
    #    isolation (suite mode forcibly drops caplog's handler — see the
    #    comment on the soft-assertion below).
    with caplog.at_level(logging.INFO):
        res = client.post(
            "/api/auth/child-session",
            json={
                "link_nonce": primed_parent_with_child["link_nonce"],
                "fingerprint": _kid_fingerprint(),
            },
        )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["requires_otp"] is True

    # 3. Cache MUST now be warm (the helper warms it on a successful
    #    decrypt fallback). This is the strongest single-assertion proof
    #    that the persistent column was read + decrypted: the only code
    #    path that warms ``_LATEST_PARENT_EMAILS`` from a cold cache is
    #    the row-fallback branch inside ``get_parent_email``.
    assert (
        get_parent_email_if_known(primed_parent_with_child["parent_id"])
        == primed_parent_with_child["email"]
    ), (
        "Footgun 1 has regressed: the parent's email was not loaded from "
        "the alerts_email_encrypted column after a simulated restart."
    )

    # 4. The LocalCaptureProvider records the underlying send_otp() call.
    captured = mock_email.get_last_capture(primed_parent_with_child["email"])
    assert captured is not None, (
        "LocalCaptureProvider has no capture for the parent's email — the "
        "new-device OTP was not actually delivered after restart"
    )
    assert captured.purpose == "new_device"
    assert captured.code  # 6-digit numeric OTP

    # 5. Soft check on the ``delivered: true`` log line. caplog's handler
    #    can be cleared by the structured logger's ``configure()`` when
    #    other test modules import main first; in that case we skip this
    #    assertion. The capture-buffer assertion above is the durable
    #    invariant.
    parent_h = hash_id(primed_parent_with_child["parent_id"])
    dispatch_records = [
        r for r in caplog.records if r.message == "new_device_otp_dispatch"
    ]
    if dispatch_records:
        matching = [
            r
            for r in dispatch_records
            if getattr(r, "parent_id_hash", None) == parent_h
        ]
        assert matching, (
            "new_device_otp_dispatch fired but for a different parent — "
            "expected this test's parent_id_hash"
        )
        assert getattr(matching[-1], "delivered", None) is True, (
            "Footgun 1 has regressed: new_device_otp_dispatch logged "
            "delivered=False after a simulated backend restart."
        )


def test_verify_otp_overwrites_encrypted_email_on_login(
    client: TestClient, mock_email: Any, pg_engine: Any
) -> None:
    """An existing parent's column is refreshed on every successful login.

    Pre-deploy parents (NULL column) are intentionally backfilled by
    their next login — this test pins that contract.
    """
    factory = async_sessionmaker(pg_engine, expire_on_commit=False, class_=AsyncSession)

    # Stand up a parent row with NO encrypted email — the pre-migration shape.
    email = f"backfill-{uuid.uuid4().hex[:8]}@example.com"
    import asyncio  # noqa: PLC0415

    from services.auth_service import _email_hash  # noqa: PLC0415

    async def insert_legacy_parent() -> uuid.UUID:
        async with factory() as db:
            p = Parent(
                email_hash=_email_hash(email),
                kdf_salt=b"\x01" * 16,
                kdf_iterations=600_000,
                wrapped_master_key=b"WMK_PLACEHOLDER",
                wrapped_master_key_nonce=b"\x00" * 12,
                alerts_email_encrypted=None,  # pre-deploy shape
            )
            db.add(p)
            await db.commit()
            return p.id

    parent_id = asyncio.get_event_loop().run_until_complete(insert_legacy_parent())

    # Drive the OTP request + verify through the HTTP layer so the full
    # path runs (rate-limit bucket, audit log, alerts_email overwrite).
    res = client.post(
        "/api/auth/request-otp",
        json={"email": email, "purpose": "login"},
    )
    assert res.status_code == 200, res.text
    captured = mock_email.get_last_capture(email)
    assert captured is not None

    res = client.post(
        "/api/auth/verify-otp",
        json={"email": email, "code": captured.code, "purpose": "login"},
    )
    assert res.status_code == 200, res.text

    # The legacy NULL column MUST now hold a valid envelope.
    async def reread_parent() -> Parent | None:
        async with factory() as db:
            return await db.scalar(select(Parent).where(Parent.id == parent_id))

    refreshed = asyncio.get_event_loop().run_until_complete(reread_parent())
    assert refreshed is not None
    assert refreshed.alerts_email_encrypted is not None
    assert (
        decrypt_with_server_kek(bytes(refreshed.alerts_email_encrypted)).decode(
            "utf-8"
        )
        == email
    )
