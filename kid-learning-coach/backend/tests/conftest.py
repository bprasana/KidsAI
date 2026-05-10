"""Shared pytest fixtures."""

from __future__ import annotations

import os

import pytest


def pytest_configure(config: pytest.Config) -> None:
    os.environ.setdefault("ENV", "test")
    os.environ.setdefault("LOG_LEVEL", "WARNING")
    os.environ.setdefault(
        "JWT_SECRET", "test-jwt-secret-test-jwt-secret-test"
    )
    os.environ.setdefault(
        "CHILD_LINK_SECRET", "test-link-secret-test-link-secret-test"
    )
    # 32 zero bytes, base64-encoded -- deterministic for tests
    os.environ.setdefault(
        "SERVER_KEK_BASE64",
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
    )
