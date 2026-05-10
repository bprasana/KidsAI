"""Email provider: local capture works; Gmail provider is constructible."""

from __future__ import annotations

import pytest

from services.email_service import (
    GmailSmtpProvider,
    LocalCaptureProvider,
    get_email_provider,
    reset_email_provider,
)


@pytest.fixture(autouse=True)
def _reset_provider() -> None:
    reset_email_provider()
    yield
    reset_email_provider()


async def test_local_capture_provider_captures() -> None:
    provider = LocalCaptureProvider()
    await provider.send_otp("Alice@Example.com", "123456", "login", 5)
    captured = provider.get_last_capture("alice@example.com")
    assert captured is not None
    assert captured.code == "123456"
    assert captured.purpose == "login"
    assert captured.to_email == "alice@example.com"


async def test_local_capture_provider_returns_most_recent() -> None:
    provider = LocalCaptureProvider()
    await provider.send_otp("a@x.com", "111111", "login", 5)
    await provider.send_otp("a@x.com", "222222", "login", 5)
    await provider.send_otp("b@x.com", "333333", "login", 5)
    assert (provider.get_last_capture("a@x.com") or _MISSING).code == "222222"
    assert (provider.get_last_capture("b@x.com") or _MISSING).code == "333333"
    assert provider.get_last_capture("c@x.com") is None


def test_gmail_provider_constructible_without_send() -> None:
    provider = GmailSmtpProvider(
        host="smtp.gmail.com",
        port=587,
        username="x@gmail.com",
        password="dummy",
        from_addr="x@gmail.com",
    )
    assert provider.get_last_capture("x@gmail.com") is None


def test_get_email_provider_returns_local_in_test_env() -> None:
    provider = get_email_provider()
    assert isinstance(provider, LocalCaptureProvider)


class _Missing:
    code = "<missing>"
    purpose = "<missing>"


_MISSING = _Missing()
