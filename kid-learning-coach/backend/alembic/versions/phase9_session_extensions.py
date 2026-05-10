"""Phase 9.1 session lifecycle: kid-requested time extensions.

Adds two columns to ``child_sessions`` so the orchestrator + dashboard can
track how many times the child extended their session and the per-extension
audit trail (when, how many minutes, who requested):

- ``extended_count integer not null default 0``
- ``extension_history_json jsonb nullable``

This migration is intentionally tiny and chains off the parallel agent's
metrics-foundation migration. It does NOT touch ``metric_events`` or
``kid_feedback`` (sibling agent owns those).

Revision ID: phase9_session_extensions
Revises: phase9_metrics_foundation
Create Date: 2026-05-09
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "phase9_session_extensions"
down_revision = "phase9_metrics_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "child_sessions",
        sa.Column(
            "extended_count",
            sa.Integer,
            nullable=False,
            server_default=sa.text("0"),
            comment=(
                "Number of times the kid (or system) extended this session. "
                "Capped by services.config.session_policy.MAX_EXTENSIONS_PER_SESSION."
            ),
        ),
    )
    op.add_column(
        "child_sessions",
        sa.Column(
            "extension_history_json",
            postgresql.JSONB,
            nullable=True,
            comment=(
                "Append-only log of {at, minutes, requester} dicts; the row is "
                "rewritten in full on each extension because the list is small."
            ),
        ),
    )


def downgrade() -> None:
    op.drop_column("child_sessions", "extension_history_json")
    op.drop_column("child_sessions", "extended_count")
