"""Pydantic request / response models for the auth service.

All API payloads use these models; route handlers must not return raw dicts.
Bytes fields are serialized as base64-url by Pydantic's default behaviour
(``bytes`` -> base64-encoded string in JSON).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, EmailStr, Field

from models.dashboard_models import Base64Field

OtpPurpose = Literal["login", "new_device", "passphrase_reset"]


class SignupRequest(BaseModel):
    email: EmailStr
    wrapped_master_key: Base64Field
    wrapped_master_key_nonce: Base64Field
    salt: Base64Field
    kdf_iterations: int = 600_000


class SignupResponse(BaseModel):
    parent_id: str
    created: bool = True


class RequestOtpRequest(BaseModel):
    email: EmailStr
    purpose: OtpPurpose = "login"
    context: dict[str, Any] | None = None


class RequestOtpResponse(BaseModel):
    sent: bool = True
    expires_in_seconds: int


class VerifyOtpRequest(BaseModel):
    email: EmailStr
    code: str
    purpose: OtpPurpose = "login"


class ChildSummary(BaseModel):
    id: str
    nickname_hint: str | None
    link_url: str
    session_minutes: int
    active_hours_start: int
    active_hours_end: int
    has_active_grant: bool
    grant_expires_at: datetime | None
    # Wrapped child key (CK) under the parent's master key (MK). Sent to the
    # dashboard so the parent's browser can unwrap CK and (a) issue a kid-access
    # grant and (b) decrypt the child's encrypted weekly report. Encoded as
    # base64 over the wire by the symmetric Base64Field type.
    wrapped_child_key_mk: Base64Field
    wrapped_child_key_mk_nonce: Base64Field
    # Phase 9.2 BE gap B — extension policy mirrors the ChildDetailResponse
    # pair so the dashboard can render current values without a second fetch.
    # ``None`` means "inherit MAX_EXTENSIONS_PER_SESSION from session_policy".
    max_extensions_per_session: int | None = None
    allow_kid_extension_without_otp: bool = True


class VerifyOtpResponse(BaseModel):
    jwt: str
    expires_at: datetime
    wrapped_master_key: Base64Field
    wrapped_master_key_nonce: Base64Field
    salt: Base64Field
    kdf_iterations: int
    parent_id: str
    children: list[ChildSummary] = Field(default_factory=list)


class KillSessionRequest(BaseModel):
    child_session_id: str


class IssueGrantRequest(BaseModel):
    child_id: str
    child_key_b64: str
    days: int | None = None


class IssueGrantResponse(BaseModel):
    grant_id: str
    expires_at: datetime


class GrantSummary(BaseModel):
    grant_id: str
    child_id: str
    issued_at: datetime
    expires_at: datetime
    revoked_at: datetime | None


class FingerprintInput(BaseModel):
    user_agent: str
    screen: str
    tz: str
    lang: str


class KidStartSessionRequest(BaseModel):
    link_nonce: str
    fingerprint: FingerprintInput


class KidStartSessionResponse(BaseModel):
    child_session_id: str | None = None
    jwt: str | None = None
    ws_url: str | None = None
    ends_at: datetime | None = None
    requires_otp: bool = False
    message: str | None = None


class SessionStatusResponse(BaseModel):
    active: bool
    role: Literal["parent", "child"]
    expires_at: datetime
    subject_id: str


class ExtendSessionRequest(BaseModel):
    """Body for POST /api/chat/extend-session.

    ``minutes`` defaults to 15 if omitted; the route validates it is one of
    the allowed increments declared in
    :mod:`config.session_policy.EXTENSION_INCREMENTS`.
    """

    minutes: int = 15


class ExtensionEntry(BaseModel):
    """One row of ``child_sessions.extension_history_json``."""

    at: datetime
    minutes: int
    requester: Literal["child", "parent", "system"]


class ExtendSessionResponse(BaseModel):
    """Response shape for POST /api/chat/extend-session.

    The newly issued ``jwt`` keeps the same ``jti`` as the previous one
    (the session row's ``jwt_jti`` does NOT change), so any in-flight
    WebSocket connection authenticated under the prior token continues to
    work — the kid's HTTP layer just adopts the new JWT for its longer
    ``exp``.
    """

    ends_at: datetime
    extended_count: int
    jwt: str
    minutes_added: int
    history: list[ExtensionEntry] = Field(default_factory=list)


class TimeWarningFrame(BaseModel):
    """WebSocket frame emitted to the kid when ~5 minutes remain.

    Mirrored to the parent live mirror with the same ``type`` so the
    dashboard can show "your child is approaching session end".
    """

    type: Literal["time_warning"] = "time_warning"
    minutes_remaining: int
    can_extend: bool = True


class SessionExtendedFrame(BaseModel):
    """WebSocket frame emitted to the parent live mirror after a successful
    extension. Carries the new ends_at and the running extended_count so
    the dashboard can update without a re-fetch."""

    type: Literal["session_extended"] = "session_extended"
    minutes_added: int
    ends_at: datetime
    extended_count: int


class ErrorResponse(BaseModel):
    detail: str
