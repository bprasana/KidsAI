"""Unit tests for ``services.alert_service`` (DA-8)."""

from __future__ import annotations

import uuid

import pytest

from services.alert_service import (
    ALERT_PURPOSE,
    ALERT_SUBJECT,
    build_cta_url,
    get_alert_captures,
    get_parent_email_if_known,
    remember_parent_email,
    reset_alert_state,
    send_report_ready_alert,
)
from services.email_service import LocalCaptureProvider


@pytest.fixture(autouse=True)
def _reset() -> None:
    reset_alert_state()
    yield
    reset_alert_state()


def test_remember_and_lookup_roundtrip() -> None:
    parent_id = str(uuid.uuid4())
    remember_parent_email(parent_id, "Alice@Example.com  ")
    assert get_parent_email_if_known(parent_id) == "alice@example.com"


def test_lookup_returns_none_when_unknown() -> None:
    assert get_parent_email_if_known(str(uuid.uuid4())) is None


def test_remember_ignores_blank_inputs() -> None:
    remember_parent_email("", "alice@example.com")
    remember_parent_email("p-1", "")
    remember_parent_email("p-1", "   ")
    assert get_parent_email_if_known("p-1") is None


def test_remember_overwrite_is_idempotent() -> None:
    remember_parent_email("p-1", "old@example.com")
    remember_parent_email("p-1", "new@example.com")
    assert get_parent_email_if_known("p-1") == "new@example.com"


# ---------------------------------------------------------------------------
# send_report_ready_alert


async def test_send_alert_returns_false_when_email_unknown() -> None:
    provider = LocalCaptureProvider()
    parent_id = str(uuid.uuid4())
    child_id = str(uuid.uuid4())
    sent = await send_report_ready_alert(parent_id, child_id, provider)
    assert sent is False
    assert get_alert_captures() == []
    assert provider.get_last_capture("anyone@example.com") is None


async def test_send_alert_with_local_capture_returns_true_and_captures() -> None:
    parent_id = str(uuid.uuid4())
    child_id = str(uuid.uuid4())
    remember_parent_email(parent_id, "alice@example.com")
    provider = LocalCaptureProvider()

    sent = await send_report_ready_alert(parent_id, child_id, provider)
    assert sent is True

    # local provider records the underlying send_otp() call
    captured = provider.get_last_capture("alice@example.com")
    assert captured is not None
    assert captured.purpose == ALERT_PURPOSE
    cta_url = build_cta_url(child_id)
    assert captured.code == cta_url

    # alert_service's own capture buffer records subject + body for inspection
    captures = get_alert_captures()
    assert len(captures) == 1
    cap = captures[0]
    assert cap.to_email == "alice@example.com"
    assert cap.subject == ALERT_SUBJECT
    assert cap.parent_id == parent_id
    assert cap.child_id == child_id
    # body must NOT contain any child-specific data beyond the CTA URL
    assert cta_url in cap.body
    # subject + body must NOT contain a nickname or content-style fields
    forbidden = ["Sparky", "fractions", "transcript", "wiki", "session_summary"]
    for token in forbidden:
        assert token not in cap.subject
        assert token not in cap.body


async def test_send_alert_handles_provider_exception() -> None:
    """If the underlying provider raises, we return False and don't capture."""

    class _BoomProvider(LocalCaptureProvider):
        async def send_otp(  # type: ignore[override]
            self, to_email: str, code: str, purpose: str, ttl_minutes: int
        ) -> None:
            raise RuntimeError("smtp explosion")

    parent_id = str(uuid.uuid4())
    child_id = str(uuid.uuid4())
    remember_parent_email(parent_id, "alice@example.com")
    sent = await send_report_ready_alert(parent_id, child_id, _BoomProvider())
    assert sent is False
    assert get_alert_captures() == []
