"""Email provider abstraction.

Two implementations:

- :class:`GmailSmtpProvider` — production path using ``aiosmtplib`` (STARTTLS,
  port 587) with a Gmail App Password supplied via ``settings.smtp_*``.
- :class:`LocalCaptureProvider` — test path that captures sent OTPs in an
  in-memory ring buffer so the dev-only ``/dev/last-otp`` route and unit tests
  can fetch them without hitting real Gmail.

The OTP body is plain text and **never echoed** to logs. Subjects are PII-free.
"""

from __future__ import annotations

import os
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from typing import Protocol

import aiosmtplib

from utils.config import get_settings
from utils.logger import get_logger, hash_id

log = get_logger(__name__)


@dataclass(frozen=True)
class CapturedEmail:
    """A single captured OTP (test mode only)."""

    to_email: str
    code: str
    purpose: str
    captured_at: datetime


class EmailProvider(Protocol):
    """Common interface for OTP email delivery."""

    async def send_otp(
        self, to_email: str, code: str, purpose: str, ttl_minutes: int
    ) -> None: ...

    def get_last_capture(self, to_email: str) -> CapturedEmail | None: ...


def _subject_for(purpose: str) -> str:
    if purpose == "new_device":
        return "New device sign-in code"
    if purpose == "passphrase_reset":
        return "Passphrase reset code"
    return "Your sign-in code"


def _body_for(code: str, purpose: str, ttl_minutes: int) -> str:
    intro: Mapping[str, str] = {
        "login": "Use the code below to sign in to Kid Learning Coach.",
        "new_device": (
            "A new device is trying to start your child's session. "
            "Use the code below to approve it."
        ),
        "passphrase_reset": "Use the code below to reset your passphrase.",
    }
    line = intro.get(purpose, intro["login"])
    return (
        f"{line}\n\n"
        f"Code: {code}\n"
        f"This code expires in {ttl_minutes} minutes.\n\n"
        "If you did not request this, you can ignore this email."
    )


class LocalCaptureProvider:
    """In-memory provider for tests / dev. Keeps the last ``maxlen`` OTPs."""

    def __init__(self, maxlen: int = 64) -> None:
        self._buf: deque[CapturedEmail] = deque(maxlen=maxlen)

    async def send_otp(
        self, to_email: str, code: str, purpose: str, ttl_minutes: int
    ) -> None:
        captured = CapturedEmail(
            to_email=to_email.lower(),
            code=code,
            purpose=purpose,
            captured_at=datetime.now(UTC),
        )
        self._buf.append(captured)
        log.info(
            "otp_captured_local",
            extra={
                "parent_id_hash": hash_id(to_email.lower()),
                "purpose": purpose,
                "provider": "local",
            },
        )

    def get_last_capture(self, to_email: str) -> CapturedEmail | None:
        target = to_email.lower()
        for captured in reversed(self._buf):
            if captured.to_email == target:
                return captured
        return None


class GmailSmtpProvider:
    """Sends OTP via Gmail SMTP (STARTTLS on 587) using ``aiosmtplib``.

    The user must have generated a Gmail App Password and set
    ``SMTP_USERNAME`` / ``SMTP_PASSWORD`` / ``SMTP_FROM`` in env.
    """

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        from_addr: str,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._from = from_addr or username

    async def send_otp(
        self, to_email: str, code: str, purpose: str, ttl_minutes: int
    ) -> None:
        msg = EmailMessage()
        msg["From"] = self._from
        msg["To"] = to_email
        msg["Subject"] = _subject_for(purpose)
        msg.set_content(_body_for(code, purpose, ttl_minutes))
        await aiosmtplib.send(
            msg,
            hostname=self._host,
            port=self._port,
            start_tls=True,
            username=self._username,
            password=self._password,
        )
        log.info(
            "otp_sent_smtp",
            extra={
                "parent_id_hash": hash_id(to_email.lower()),
                "purpose": purpose,
                "provider": "gmail",
            },
        )

    def get_last_capture(self, to_email: str) -> CapturedEmail | None:
        return None


_singleton: EmailProvider | None = None


def get_email_provider() -> EmailProvider:
    """Return a process-wide cached provider, picked from settings."""
    global _singleton
    if _singleton is not None:
        return _singleton
    settings = get_settings()
    use_live = bool(int(os.environ.get("RUN_LIVE_SMTP", "0") or "0"))
    if settings.is_test or not use_live:
        _singleton = LocalCaptureProvider()
        return _singleton
    _singleton = GmailSmtpProvider(
        host=settings.smtp_host,
        port=settings.smtp_port,
        username=settings.smtp_username,
        password=settings.smtp_password,
        from_addr=settings.smtp_from,
    )
    return _singleton


def reset_email_provider() -> None:
    """Drop the cached provider — used by tests to swap implementations."""
    global _singleton
    _singleton = None
