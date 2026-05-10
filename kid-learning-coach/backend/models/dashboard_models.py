"""Pydantic models for the parent dashboard API."""

from __future__ import annotations

import base64
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field, PlainSerializer


def _to_bytes(v: Any) -> bytes:
    """Accept either raw ``bytes`` (e.g. coming from a SQLAlchemy column) or a
    base64-encoded ``str`` (incoming JSON). Returns raw bytes either way."""
    if isinstance(v, bytes | bytearray | memoryview):
        return bytes(v)
    if isinstance(v, str):
        return base64.b64decode(v, validate=True)
    raise TypeError(f"expected bytes or base64 str, got {type(v).__name__}")


def _to_b64(v: bytes) -> str:
    return base64.b64encode(v).decode("ascii")


# Symmetric base64<->bytes type:
# - INPUT (request bodies): accepts either a base64 string or raw bytes.
# - OUTPUT (response models reading from the DB): always emits a base64 string.
# Pydantic's built-in ``Base64Bytes`` only does input decoding correctly; on
# output it re-decodes already-raw bytes and crashes for non-base64 byte
# patterns (e.g. AES-GCM ciphertext or random child keys).
Base64Field = Annotated[
    bytes,
    BeforeValidator(_to_bytes),
    PlainSerializer(_to_b64, return_type=str),
]


class CreateChildRequest(BaseModel):
    nickname_hint: str | None = Field(default=None, max_length=64)
    wrapped_child_key_mk: Base64Field
    wrapped_child_key_mk_nonce: Base64Field
    session_minutes: int = 30
    active_hours_start: int = 8
    active_hours_end: int = 20


class ChildDetailResponse(BaseModel):
    id: str
    nickname_hint: str | None
    link_url: str
    session_minutes: int
    active_hours_start: int
    active_hours_end: int
    has_active_grant: bool
    grant_expires_at: datetime | None
    wrapped_child_key_mk: Base64Field
    wrapped_child_key_mk_nonce: Base64Field
    created_at: datetime
    # Phase 9.2 BE gap B — per-child extension policy. ``None`` means
    # "inherit the global config.session_policy.MAX_EXTENSIONS_PER_SESSION
    # cap". The dashboard renders ``None`` as "use global default".
    max_extensions_per_session: int | None = None
    # Today there is no OTP gate on the kid's extend-session call; this
    # field is persisted now so a future "require parent re-auth before
    # extending" toggle has somewhere to land. ``True`` (default) matches
    # today's behaviour exactly.
    allow_kid_extension_without_otp: bool = True


class UpdateChildRequest(BaseModel):
    nickname_hint: str | None = None
    session_minutes: int | None = None
    active_hours_start: int | None = None
    active_hours_end: int | None = None
    # Phase 9.2 BE gap B — per-child extension policy overrides. Both
    # fields are independently optional so PATCHing one does not clobber
    # the other. The route layer enforces the 0..6 numeric range; the
    # boolean has no constraint beyond its type.
    max_extensions_per_session: int | None = Field(
        default=None,
        ge=0,
        le=6,
        description=(
            "Per-child override for the global MAX_EXTENSIONS_PER_SESSION "
            "cap (0..6). Send null to inherit the global default."
        ),
    )
    allow_kid_extension_without_otp: bool | None = Field(
        default=None,
        description=(
            "Reserved for a future revision that gates extensions behind a "
            "parent OTP. True (default) keeps today's behaviour: the kid "
            "extends with the existing JWT. False is parsed and stored "
            "today but does not change runtime behaviour yet."
        ),
    )


class ReportSummary(BaseModel):
    """Summary card per session, decryptable client-side."""

    child_session_id: str
    started_at: datetime
    ended_at: datetime | None
    end_reason: str | None
    duration_minutes: int
    has_compiled_report: bool


class EncryptedReportResponse(BaseModel):
    """Wraps an encrypted JSON report so the parent can decrypt it client-side
    using their CK (which they unwrap from MK in the browser).

    ``ciphertext`` and ``nonce`` are serialized as base64 strings on the wire.
    Real AES-GCM ciphertext is rarely valid utf-8, so we MUST NOT use raw
    ``bytes`` here (Pydantic v2 would utf-8-encode/decode them and 500).
    """

    child_id: str
    last_updated_at: datetime | None
    ciphertext: Base64Field
    nonce: Base64Field


class LiveSessionInfo(BaseModel):
    child_session_id: str
    child_id: str
    started_at: datetime
    ends_at: datetime
    is_active: bool
    has_open_ws: bool = False
    extended_count: int = 0


class LiveTranscriptFrame(BaseModel):
    """One message replayed for the parent live view. The orchestrator pushes
    these to a per-session pub/sub buffer; the parent WS reads from that buffer.
    """

    role: Literal["user", "assistant", "system"]
    content: str
    timestamp: datetime


class PendingDeviceAlert(BaseModel):
    """Wire shape for a single pending new-device approval.

    Mirrors ``PendingDeviceAlert`` in ``frontend/src/types/dashboard.ts`` and
    is the unit of payload returned by ``GET /api/dashboard/alerts``. The
    ``device_id_hash`` is the device row's ``fingerprint_hash`` (sha256-hex),
    NOT the device UUID — the UI uses it as an opaque key.
    """

    kind: Literal["new_device"] = "new_device"
    child_id: str
    child_nickname_hint: str | None = None
    device_id_hash: str
    otp_sent_at: datetime
    parent_email_hint: str | None = None


class AlertsResponse(BaseModel):
    """Envelope returned by ``GET /api/dashboard/alerts``."""

    alerts: list[PendingDeviceAlert]
