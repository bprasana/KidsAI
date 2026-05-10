"""JWT helpers: encode/decode, no PII in payload, expiry, role check."""

from __future__ import annotations

import time
import uuid

import pytest
from jose import jwt as jose_jwt

from utils.config import get_settings
from utils.jwt_helpers import (
    JwtValidationError,
    decode_jwt,
    issue_child_jwt,
    issue_parent_jwt,
)
from utils.logger import hash_id


def test_parent_jwt_encodes_only_hashed_id() -> None:
    parent_id = str(uuid.uuid4())
    token, _ = issue_parent_jwt(parent_id, jti="jti-123", ttl_hours=1)
    settings = get_settings()
    payload = jose_jwt.decode(
        token, settings.jwt_secret, algorithms=[settings.jwt_algorithm]
    )
    assert payload["sub"] == hash_id(parent_id)
    assert parent_id not in token
    assert payload["role"] == "parent"
    assert payload["jti"] == "jti-123"
    assert "email" not in payload
    assert "passphrase" not in payload


def test_child_jwt_encodes_only_hashed_ids() -> None:
    child_id = str(uuid.uuid4())
    cs_id = str(uuid.uuid4())
    token, _ = issue_child_jwt(child_id, cs_id, jti="jti-c", ttl_minutes=10)
    settings = get_settings()
    payload = jose_jwt.decode(
        token, settings.jwt_secret, algorithms=[settings.jwt_algorithm]
    )
    assert payload["sub"] == hash_id(child_id)
    assert payload["csid"] == hash_id(cs_id)
    assert child_id not in token
    assert cs_id not in token


def test_decode_jwt_role_check() -> None:
    parent_id = str(uuid.uuid4())
    token, _ = issue_parent_jwt(parent_id, jti="jti-r", ttl_hours=1)
    decoded = decode_jwt(token, "parent")
    assert decoded["jti"] == "jti-r"
    with pytest.raises(JwtValidationError):
        decode_jwt(token, "child")


def test_decode_jwt_rejects_expired() -> None:
    parent_id = str(uuid.uuid4())
    settings = get_settings()
    payload = {
        "sub": hash_id(parent_id),
        "jti": "old",
        "role": "parent",
        "iat": int(time.time()) - 3600,
        "exp": int(time.time()) - 1800,
    }
    token = jose_jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    with pytest.raises(JwtValidationError):
        decode_jwt(token, "parent")


def test_decode_jwt_rejects_garbage() -> None:
    with pytest.raises(JwtValidationError):
        decode_jwt("not.a.jwt", "parent")
