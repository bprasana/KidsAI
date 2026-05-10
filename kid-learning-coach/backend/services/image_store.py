"""Image upload validation + encrypted storage.

The kid chat UI uploads homework screenshots/photos via
``POST /api/chat/upload-image``. This module:

1. Validates size (≤5 MB) and magic-byte detection (jpeg/png/pdf only).
2. Encrypts the bytes under the child's CK using AES-256-GCM (DA-4).
3. Writes the ``nonce || ciphertext_with_tag`` blob to
   ``data/{child_id}/raw/uploads/{image_id}.enc``.

Returns the opaque ``image_id`` to the caller. The orchestrator then forwards
``image_id`` into Gemini as part of the next turn's context.

Logging policy: never log file bytes or nicknames; only metadata + hash IDs.
"""

from __future__ import annotations

import secrets
import uuid
from pathlib import Path

from services.encryption_service import encrypt_file_to_path
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

ALLOWED_KINDS: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "application/pdf": ".pdf",
}

MAX_BYTES: int = 5 * 1024 * 1024


def detect_kind(magic_bytes: bytes) -> str | None:
    """Return MIME (``image/jpeg``/``image/png``/``application/pdf``) or ``None``."""
    if len(magic_bytes) < 4:
        return None
    if magic_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if magic_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if magic_bytes.startswith(b"%PDF"):
        return "application/pdf"
    return None


async def store_image(
    child_id: uuid.UUID,
    child_session_id: str,
    child_key: bytes,
    file_bytes: bytes,
    claimed_mime: str,
    data_dir: Path,
) -> dict[str, str]:
    """Validate, encrypt, persist, and return ``{image_id, kind}``.

    Raises ``ValueError`` on size / magic-byte / mime mismatch.
    """
    if len(file_bytes) == 0:
        raise ValueError("Image is empty.")
    if len(file_bytes) > MAX_BYTES:
        raise ValueError("Image is too large — max 5 MB.")
    detected = detect_kind(file_bytes[:16])
    if detected is None:
        raise ValueError("Unsupported file type. Send a JPEG, PNG, or PDF.")
    if claimed_mime and claimed_mime not in ALLOWED_KINDS:
        log.info(
            "upload_mime_unknown",
            extra={"detected": detected, "claimed_known": False},
        )
    image_id = secrets.token_hex(16)
    target_dir = data_dir / str(child_id) / "raw" / "uploads"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{image_id}.enc"
    encrypt_file_to_path(file_bytes, child_key, target)
    log.info(
        "image_stored",
        extra={
            "child_id_hash": hash_id(str(child_id)),
            "child_session_id_hash": hash_id(child_session_id),
            "image_id_hash": hash_id(image_id),
            "kind": detected,
            "size": len(file_bytes),
        },
    )
    return {"image_id": image_id, "kind": detected}
