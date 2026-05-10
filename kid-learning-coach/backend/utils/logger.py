"""Structured JSON logger with PII redaction.

All services MUST use `get_logger(__name__)` instead of `print` or
`logging.getLogger` directly. The redaction filter drops or masks any
log record extra/field whose key matches a PII pattern.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

PII_KEY_PATTERN = re.compile(
    r"(?i)(email|otp|passphrase|password|secret|token|key|message|content|"
    r"transcript|prompt|response|body|text|payload)"
)
"""Field names that get fully redacted (case-insensitive substring match)."""

REDACTED = "[REDACTED]"


class _RedactionFilter(logging.Filter):
    """Strip PII fields from a record's extras, replacing values with [REDACTED]."""

    def filter(self, record: logging.LogRecord) -> bool:
        for key in list(record.__dict__.keys()):
            if key in _RESERVED_LOG_KEYS:
                continue
            if PII_KEY_PATTERN.search(key):
                record.__dict__[key] = REDACTED
        return True


_RESERVED_LOG_KEYS = {
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "message", "asctime", "taskName",
}


class _JsonFormatter(logging.Formatter):
    """Render each log record as a single-line JSON object."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key in _RESERVED_LOG_KEYS:
                continue
            try:
                json.dumps(value)
                payload[key] = value
            except (TypeError, ValueError):
                payload[key] = repr(value)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, separators=(",", ":"))


_configured = False


def configure(level: str = "INFO") -> None:
    """Idempotent root-logger configuration."""
    global _configured
    if _configured:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_JsonFormatter())
    handler.addFilter(_RedactionFilter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())
    _configured = True


def get_logger(name: str) -> logging.Logger:
    """Return a configured logger; auto-initialises on first call."""
    if not _configured:
        configure()
    return logging.getLogger(name)


def hash_id(value: str, length: int = 12) -> str:
    """Return a short, stable, non-reversible identifier for logging.

    Used to log "which parent" or "which child" without leaking the real id.
    """
    import hashlib
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]
