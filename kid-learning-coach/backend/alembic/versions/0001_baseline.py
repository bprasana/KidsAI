"""Baseline schema: parents, children, devices, otp_challenges,
parent_sessions, child_sessions, kid_access_grants, audit_log.

All PII is hashed (email_hash) or stored as ciphertext blobs (wrapped keys).
No plaintext email, OTP, or content is ever persisted in any column.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-05-08
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute('CREATE EXTENSION IF NOT EXISTS "pgcrypto"')

    op.create_table(
        "parents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("email_hash", sa.String(64), nullable=False, unique=True,
                  comment="SHA-256(lowercased email) -- the only email derivative we persist"),
        sa.Column("display_name_ciphertext", sa.LargeBinary, nullable=True,
                  comment="AES-GCM blob -- nickname only, MK-wrapped"),
        sa.Column("kdf_salt", sa.LargeBinary(16), nullable=False),
        sa.Column("kdf_iterations", sa.Integer, nullable=False, server_default=sa.text("600000")),
        sa.Column("wrapped_master_key", sa.LargeBinary, nullable=False,
                  comment="AES-GCM(MK) under wrapping_key=PBKDF2(passphrase, salt)"),
        sa.Column("wrapped_master_key_nonce", sa.LargeBinary(12), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "children",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("parent_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("parents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("nickname_hint", sa.String(64), nullable=True,
                  comment="Optional non-PII label parent picks (e.g. 'older one')"),
        sa.Column("wrapped_child_key_mk", sa.LargeBinary, nullable=False,
                  comment="AES-GCM(CK) under MK -- parent dashboard path"),
        sa.Column("wrapped_child_key_mk_nonce", sa.LargeBinary(12), nullable=False),
        sa.Column("link_token_nonce", sa.String(64), nullable=False, unique=True,
                  comment="Random nonce baked into the kid URL, lookup key"),
        sa.Column("link_revoked", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("session_minutes", sa.Integer, nullable=False, server_default=sa.text("30")),
        sa.Column("active_hours_start", sa.Integer, nullable=False, server_default=sa.text("8"),
                  comment="0-23, local hour"),
        sa.Column("active_hours_end", sa.Integer, nullable=False, server_default=sa.text("20")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )
    op.create_index("ix_children_parent_id", "children", ["parent_id"])

    op.create_table(
        "devices",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("child_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("children.id", ondelete="CASCADE"), nullable=False),
        sa.Column("fingerprint_hash", sa.String(64), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.UniqueConstraint("child_id", "fingerprint_hash", name="uq_devices_child_fp"),
    )

    op.create_table(
        "otp_challenges",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("parent_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("parents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purpose", sa.String(32), nullable=False,
                  comment="login | new_device | passphrase_reset"),
        sa.Column("code_hash", sa.String(64), nullable=False,
                  comment="SHA-256(otp). Plaintext OTP never stored."),
        sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("context_json", postgresql.JSONB, nullable=True,
                  comment="Non-PII context (e.g. pending device fingerprint hash)"),
    )
    op.create_index("ix_otp_parent_purpose", "otp_challenges",
                    ["parent_id", "purpose", "created_at"])

    op.create_table(
        "parent_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("parent_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("parents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("jwt_jti", sa.String(64), nullable=False, unique=True),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "child_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("child_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("children.id", ondelete="CASCADE"), nullable=False),
        sa.Column("device_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("devices.id", ondelete="SET NULL"), nullable=True),
        sa.Column("jwt_jti", sa.String(64), nullable=False, unique=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_reason", sa.String(32), nullable=True,
                  comment="time_up | parent_kill | client_close | error"),
    )
    op.create_index("ix_child_sessions_child_id", "child_sessions", ["child_id"])

    op.create_table(
        "kid_access_grants",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("child_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("children.id", ondelete="CASCADE"), nullable=False),
        sa.Column("issued_by_parent_session_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("parent_sessions.id", ondelete="SET NULL"), nullable=True),
        sa.Column("wrapped_child_key_kek", sa.LargeBinary, nullable=False,
                  comment="AES-GCM(CK) under server KEK"),
        sa.Column("wrapped_child_key_kek_nonce", sa.LargeBinary(12), nullable=False),
        sa.Column("kek_version", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_grants_child_active", "kid_access_grants",
                    ["child_id", "expires_at"])

    op.create_table(
        "audit_log",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("actor_type", sa.String(16), nullable=False,
                  comment="parent | child | system"),
        sa.Column("actor_hash", sa.String(64), nullable=True,
                  comment="hash(parent_id) or hash(child_id), no PII"),
        sa.Column("event", sa.String(64), nullable=False,
                  comment="otp_sent | login_success | login_fail | session_start | session_end | "
                          "grant_issued | grant_revoked | kill_switch | error"),
        sa.Column("metadata_json", postgresql.JSONB, nullable=True,
                  comment="Non-PII metadata only -- enforce via redaction filter"),
    )
    op.create_index("ix_audit_ts", "audit_log", ["ts"])
    op.create_index("ix_audit_event", "audit_log", ["event", "ts"])


def downgrade() -> None:
    op.drop_table("audit_log")
    op.drop_table("kid_access_grants")
    op.drop_table("child_sessions")
    op.drop_table("parent_sessions")
    op.drop_table("otp_challenges")
    op.drop_table("devices")
    op.drop_table("children")
    op.drop_table("parents")
