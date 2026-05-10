"""Phase 9.1 metrics + kid feedback foundation.

Adds two new tables that serve admin telemetry and the kid-feedback loop:

- ``metric_events`` — append-only structured event log used by the admin
  metrics endpoint (DAU/WAU, sessions/day, OTP rates, error rates, etc.).
  Stores ONLY hashed identifiers; raw email / child name MUST NEVER be
  written into ``value_json``.
- ``kid_feedback`` — the kid's lightweight reactions (start_mood, per-turn
  thumbs/emoji, end_reflection rating). Always linked to a child + child
  session. ``payload_json`` is freeform but PII-free by convention.

Important coordination note: this migration intentionally DOES NOT touch
``child_sessions``; the parallel session-lifecycle agent owns the
``extended_count`` / ``extension_history_json`` columns and will chain
their migration off this one.

Revision ID: phase9_metrics_foundation
Revises: 0001_baseline
Create Date: 2026-05-09
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "phase9_metrics_foundation"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "metric_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "ts",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "event_type",
            sa.String(64),
            nullable=False,
            comment=(
                "Stable string label e.g. otp_sent, otp_verify_success, "
                "child_session_started, session_extended, gemini_call, "
                "audit_error. Used for filtering + aggregation."
            ),
        ),
        sa.Column(
            "actor_type",
            sa.String(16),
            nullable=False,
            comment="system | parent | child",
        ),
        sa.Column(
            "parent_id_hash",
            sa.String(64),
            nullable=True,
            comment="hash_id(parent_id), 12 chars truncated SHA-256 (NEVER raw)",
        ),
        sa.Column(
            "child_id_hash",
            sa.String(64),
            nullable=True,
            comment="hash_id(child_id), 12 chars truncated SHA-256 (NEVER raw)",
        ),
        sa.Column(
            "child_session_id_hash",
            sa.String(64),
            nullable=True,
            comment="hash_id(child_session_id) (NEVER raw)",
        ),
        sa.Column(
            "value_json",
            postgresql.JSONB,
            nullable=True,
            comment=(
                "Non-PII metadata: token counts, durations, status codes, "
                "purpose strings. NEVER message content, email, name."
            ),
        ),
    )
    op.create_index(
        "ix_metric_events_event_type_ts", "metric_events", ["event_type", "ts"]
    )
    op.create_index(
        "ix_metric_events_parent_ts", "metric_events", ["parent_id_hash", "ts"]
    )

    op.create_table(
        "kid_feedback",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "ts",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "child_session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("child_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "child_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("children.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "kind",
            sa.String(32),
            nullable=False,
            comment="start_mood | turn_reaction | end_reflection",
        ),
        sa.Column(
            "payload_json",
            postgresql.JSONB,
            nullable=False,
            comment=(
                "Per-kind shape: start_mood {mood}, turn_reaction "
                "{turn_id, reaction}, end_reflection {rating, note?}. "
                "Free-text NOTES allowed but should stay short; never PII."
            ),
        ),
    )
    op.create_index("ix_kid_feedback_child_ts", "kid_feedback", ["child_id", "ts"])


def downgrade() -> None:
    op.drop_index("ix_kid_feedback_child_ts", table_name="kid_feedback")
    op.drop_table("kid_feedback")
    op.drop_index("ix_metric_events_parent_ts", table_name="metric_events")
    op.drop_index("ix_metric_events_event_type_ts", table_name="metric_events")
    op.drop_table("metric_events")
