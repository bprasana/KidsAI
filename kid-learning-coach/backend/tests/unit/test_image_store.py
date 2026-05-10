"""Unit tests for :mod:`services.image_store` (DA-5)."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

from services.encryption_service import decrypt_file_from_path
from services.image_store import (
    ALLOWED_KINDS,
    MAX_BYTES,
    detect_kind,
    store_image,
)

JPEG_HEAD = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01"
PNG_HEAD = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
PDF_HEAD = b"%PDF-1.4\n%minimal pdf"


def _key() -> bytes:
    return os.urandom(32)


# ---------------------------------------------------------------------------
# detect_kind


def test_detect_kind_jpeg() -> None:
    assert detect_kind(JPEG_HEAD + b"x") == "image/jpeg"


def test_detect_kind_png() -> None:
    assert detect_kind(PNG_HEAD + b"x") == "image/png"


def test_detect_kind_pdf() -> None:
    assert detect_kind(PDF_HEAD) == "application/pdf"


def test_detect_kind_unknown_returns_none() -> None:
    assert detect_kind(b"GIF89a") is None
    assert detect_kind(b"") is None
    assert detect_kind(b"abc") is None


# ---------------------------------------------------------------------------
# store_image


@pytest.mark.asyncio
async def test_store_image_jpeg_roundtrip(tmp_path: Path) -> None:
    key = _key()
    data = JPEG_HEAD + os.urandom(2048)
    result = await store_image(
        child_id=uuid.uuid4(),
        child_session_id="sess-1",
        child_key=key,
        file_bytes=data,
        claimed_mime="image/jpeg",
        data_dir=tmp_path,
    )
    assert result["kind"] == "image/jpeg"
    assert result["image_id"]
    target = next(tmp_path.rglob(f"{result['image_id']}.enc"))
    plaintext = decrypt_file_from_path(target, key)
    assert plaintext == data


@pytest.mark.asyncio
async def test_store_image_rejects_oversized(tmp_path: Path) -> None:
    big = JPEG_HEAD + b"\x00" * (MAX_BYTES + 1)
    with pytest.raises(ValueError, match="too large"):
        await store_image(
            child_id=uuid.uuid4(),
            child_session_id="s",
            child_key=_key(),
            file_bytes=big,
            claimed_mime="image/jpeg",
            data_dir=tmp_path,
        )


@pytest.mark.asyncio
async def test_store_image_rejects_unknown_magic(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unsupported"):
        await store_image(
            child_id=uuid.uuid4(),
            child_session_id="s",
            child_key=_key(),
            file_bytes=b"GIF89a" + b"\x00" * 200,
            claimed_mime="image/gif",
            data_dir=tmp_path,
        )


@pytest.mark.asyncio
async def test_store_image_rejects_empty(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="empty"):
        await store_image(
            child_id=uuid.uuid4(),
            child_session_id="s",
            child_key=_key(),
            file_bytes=b"",
            claimed_mime="image/jpeg",
            data_dir=tmp_path,
        )


@pytest.mark.asyncio
async def test_store_image_pdf(tmp_path: Path) -> None:
    key = _key()
    data = PDF_HEAD + b"\nfake body content"
    result = await store_image(
        child_id=uuid.uuid4(),
        child_session_id="s",
        child_key=key,
        file_bytes=data,
        claimed_mime="application/pdf",
        data_dir=tmp_path,
    )
    assert result["kind"] == "application/pdf"


@pytest.mark.asyncio
async def test_store_image_png(tmp_path: Path) -> None:
    key = _key()
    data = PNG_HEAD + b"\x00" * 50
    result = await store_image(
        child_id=uuid.uuid4(),
        child_session_id="s",
        child_key=key,
        file_bytes=data,
        claimed_mime="image/png",
        data_dir=tmp_path,
    )
    assert result["kind"] == "image/png"


def test_allowed_kinds_table_complete() -> None:
    assert "image/jpeg" in ALLOWED_KINDS
    assert "image/png" in ALLOWED_KINDS
    assert "application/pdf" in ALLOWED_KINDS
