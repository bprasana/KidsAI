"""Verify the JSON logger redacts PII and emits parseable JSON."""

from __future__ import annotations

import io
import json
import logging

from utils.logger import _JsonFormatter, _RedactionFilter, hash_id


def _emit(record_extras: dict[str, object]) -> dict[str, object]:
    log = logging.getLogger("test.logger")
    log.handlers.clear()
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(_JsonFormatter())
    handler.addFilter(_RedactionFilter())
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.info("event", extra=record_extras)
    return json.loads(buf.getvalue().strip())


def test_redacts_email_and_otp_and_passphrase() -> None:
    payload = _emit({
        "email": "alice@example.com",
        "otp": "123456",
        "passphrase": "hunter2",
        "child_id_hash": "abc123",
    })
    assert payload["email"] == "[REDACTED]"
    assert payload["otp"] == "[REDACTED]"
    assert payload["passphrase"] == "[REDACTED]"
    assert payload["child_id_hash"] == "abc123"


def test_redacts_message_content_and_token() -> None:
    payload = _emit({
        "user_message": "the kid said something private",
        "token": "jwt.payload.sig",
        "transcript": ["a", "b"],
    })
    assert payload["user_message"] == "[REDACTED]"
    assert payload["token"] == "[REDACTED]"
    assert payload["transcript"] == "[REDACTED]"


def test_hash_id_is_deterministic_and_short() -> None:
    h1 = hash_id("parent-uuid-1")
    h2 = hash_id("parent-uuid-1")
    h3 = hash_id("parent-uuid-2")
    assert h1 == h2
    assert h1 != h3
    assert len(h1) == 12
