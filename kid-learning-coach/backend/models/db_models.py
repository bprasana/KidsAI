"""SQLAlchemy 2.0 declarative models matching the alembic baseline schema.

These models are used by services and (in tests) against an in-memory SQLite
backend. UUIDs are generated in Python so the same model files work against
both Postgres (production) and SQLite (tests) without relying on
``gen_random_uuid()``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    UniqueConstraint,
)
from sqlalchemy import (
    DateTime as SADateTime,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import JSON, TypeDecorator


def _utcnow() -> datetime:
    return datetime.now(UTC)


class _UtcDateTime(TypeDecorator[datetime]):
    """``_DT()`` that always returns UTC-aware datetimes.

    SQLite drops tzinfo on round-trip; this decorator re-attaches UTC so
    comparisons against ``datetime.now(timezone.utc)`` always work. On
    Postgres the column is a real ``timestamptz`` and the read passthrough
    is a no-op for already-aware values.
    """

    impl = SADateTime
    cache_ok = True

    def __init__(self) -> None:
        super().__init__(timezone=True)

    def process_bind_param(
        self, value: datetime | None, dialect: Any
    ) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def process_result_value(
        self, value: Any, dialect: Any
    ) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            if value.tzinfo is None:
                return value.replace(tzinfo=UTC)
            return value.astimezone(UTC)
        return None


def _DT() -> _UtcDateTime:  # noqa: N802 - column-decl shorthand
    return _UtcDateTime()


class _UUIDType(TypeDecorator[uuid.UUID]):
    """Portable UUID column: native ``UUID`` on Postgres, ``CHAR(36)`` elsewhere."""

    impl = String
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_UUID(as_uuid=True))
        return dialect.type_descriptor(String(36))

    def process_bind_param(
        self, value: uuid.UUID | str | None, dialect: Any
    ) -> str | uuid.UUID | None:
        if value is None:
            return None
        if dialect.name == "postgresql":
            return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
        return str(value)

    def process_result_value(
        self, value: Any, dialect: Any
    ) -> uuid.UUID | None:
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return value
        return uuid.UUID(str(value))


class _JSONType(TypeDecorator[Any]):
    """Portable JSON column: ``JSONB`` on Postgres, ``JSON`` elsewhere."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())


class Base(DeclarativeBase):
    """Declarative base for all auth-domain ORM models."""


class Parent(Base):
    __tablename__ = "parents"

    id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(), primary_key=True, default=uuid.uuid4
    )
    email_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    display_name_ciphertext: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    kdf_salt: Mapped[bytes] = mapped_column(LargeBinary(16), nullable=False)
    kdf_iterations: Mapped[int] = mapped_column(
        Integer, nullable=False, default=600_000
    )
    wrapped_master_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    wrapped_master_key_nonce: Mapped[bytes] = mapped_column(
        LargeBinary(12), nullable=False
    )
    # Phase 9 follow-up — Footgun 1: durable parent email persistence.
    # Stores the parent's plaintext email as
    # ``nonce(12) || ciphertext_with_tag`` under the server KEK
    # (``utils.crypto.encrypt_with_server_kek``). Populated at signup and
    # idempotently overwritten on every successful
    # ``verify_otp(purpose="login")`` so that the new-device OTP and
    # report-ready alert paths can deliver email after a backend restart
    # without waiting for the parent to re-login. NULL only for parent
    # rows created before this migration; their next login backfills it.
    alerts_email_encrypted: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        _DT(), nullable=False, default=_utcnow
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        _DT(), nullable=True
    )


class Child(Base):
    __tablename__ = "children"

    id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(), primary_key=True, default=uuid.uuid4
    )
    parent_id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(),
        ForeignKey("parents.id", ondelete="CASCADE"),
        nullable=False,
    )
    nickname_hint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    wrapped_child_key_mk: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    wrapped_child_key_mk_nonce: Mapped[bytes] = mapped_column(
        LargeBinary(12), nullable=False
    )
    link_token_nonce: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True
    )
    link_revoked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    session_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    active_hours_start: Mapped[int] = mapped_column(Integer, nullable=False, default=8)
    active_hours_end: Mapped[int] = mapped_column(Integer, nullable=False, default=20)
    # Phase 9.2 BE gap B — per-child extension policy overrides.
    # NULL means "inherit the global config.session_policy.MAX_EXTENSIONS_PER_SESSION
    # cap"; a non-NULL value (0..6, validated at the PATCH layer) overrides it for
    # this kid only. The cap is consulted in routes.chat_routes.extend_session.
    max_extensions_per_session: Mapped[int | None] = mapped_column(
        SmallInteger, nullable=True
    )
    # Reserved knob for a future "require parent re-auth before extending" toggle.
    # Today the kid extension flow uses the existing JWT (no OTP gate), so the
    # default `True` matches existing behaviour. Stored now so a future revision
    # can flip individual kids to a stricter mode without another migration.
    allow_kid_extension_without_otp: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    created_at: Mapped[datetime] = mapped_column(
        _DT(), nullable=False, default=_utcnow
    )


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (
        UniqueConstraint("child_id", "fingerprint_hash", name="uq_devices_child_fp"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(), primary_key=True, default=uuid.uuid4
    )
    child_id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(),
        ForeignKey("children.id", ondelete="CASCADE"),
        nullable=False,
    )
    fingerprint_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    approved_at: Mapped[datetime | None] = mapped_column(
        _DT(), nullable=True
    )
    first_seen_at: Mapped[datetime] = mapped_column(
        _DT(), nullable=False, default=_utcnow
    )


class OtpChallenge(Base):
    __tablename__ = "otp_challenges"

    id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(), primary_key=True, default=uuid.uuid4
    )
    parent_id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(),
        ForeignKey("parents.id", ondelete="CASCADE"),
        nullable=False,
    )
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        _DT(), nullable=False, default=_utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(
        _DT(), nullable=False
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        _DT(), nullable=True
    )
    context_json: Mapped[dict[str, Any] | None] = mapped_column(
        _JSONType(), nullable=True
    )


class ParentSession(Base):
    __tablename__ = "parent_sessions"

    id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(), primary_key=True, default=uuid.uuid4
    )
    parent_id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(),
        ForeignKey("parents.id", ondelete="CASCADE"),
        nullable=False,
    )
    jwt_jti: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    issued_at: Mapped[datetime] = mapped_column(
        _DT(), nullable=False, default=_utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(
        _DT(), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        _DT(), nullable=True
    )


class ChildSession(Base):
    __tablename__ = "child_sessions"

    id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(), primary_key=True, default=uuid.uuid4
    )
    child_id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(),
        ForeignKey("children.id", ondelete="CASCADE"),
        nullable=False,
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        _UUIDType(),
        ForeignKey("devices.id", ondelete="SET NULL"),
        nullable=True,
    )
    jwt_jti: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    started_at: Mapped[datetime] = mapped_column(
        _DT(), nullable=False, default=_utcnow
    )
    ends_at: Mapped[datetime] = mapped_column(
        _DT(), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        _DT(), nullable=True
    )
    end_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    extended_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    extension_history_json: Mapped[list[dict[str, Any]] | None] = mapped_column(
        _JSONType(), nullable=True
    )


class KidAccessGrant(Base):
    __tablename__ = "kid_access_grants"

    id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(), primary_key=True, default=uuid.uuid4
    )
    child_id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(),
        ForeignKey("children.id", ondelete="CASCADE"),
        nullable=False,
    )
    issued_by_parent_session_id: Mapped[uuid.UUID | None] = mapped_column(
        _UUIDType(),
        ForeignKey("parent_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    wrapped_child_key_kek: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    wrapped_child_key_kek_nonce: Mapped[bytes] = mapped_column(
        LargeBinary(12), nullable=False
    )
    kek_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    issued_at: Mapped[datetime] = mapped_column(
        _DT(), nullable=False, default=_utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(
        _DT(), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        _DT(), nullable=True
    )


class AuditLogEntry(Base):
    __tablename__ = "audit_log"

    id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(), primary_key=True, default=uuid.uuid4
    )
    ts: Mapped[datetime] = mapped_column(
        _DT(), nullable=False, default=_utcnow
    )
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event: Mapped[str] = mapped_column(String(64), nullable=False)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(
        _JSONType(), nullable=True
    )


class MetricEvent(Base):
    """Append-only metrics ledger (Phase 9.1).

    Hashed identifiers only — NEVER raw email, raw child name, raw transcript.
    ``value_json`` is freeform but the writer (``services.metrics_service``)
    is the one place that decides what may go in.
    """

    __tablename__ = "metric_events"

    id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(), primary_key=True, default=uuid.uuid4
    )
    ts: Mapped[datetime] = mapped_column(
        _DT(), nullable=False, default=_utcnow
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    parent_id_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    child_id_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    child_session_id_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    value_json: Mapped[dict[str, Any] | None] = mapped_column(
        _JSONType(), nullable=True
    )


class KidFeedback(Base):
    """Lightweight kid-side feedback rows (Phase 9.1).

    ``kind`` is one of ``start_mood``, ``turn_reaction``, ``end_reflection``.
    The shape of ``payload_json`` is documented per-kind in
    :mod:`routes.feedback_routes` and validated at the route layer.
    """

    __tablename__ = "kid_feedback"

    id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(), primary_key=True, default=uuid.uuid4
    )
    ts: Mapped[datetime] = mapped_column(
        _DT(), nullable=False, default=_utcnow
    )
    child_session_id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(),
        ForeignKey("child_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    child_id: Mapped[uuid.UUID] = mapped_column(
        _UUIDType(),
        ForeignKey("children.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(
        _JSONType(), nullable=False
    )
