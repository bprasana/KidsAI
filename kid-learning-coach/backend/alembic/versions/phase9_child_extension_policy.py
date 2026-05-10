"""Phase 9.2 BE gap B — per-child extension policy fields.

Adds two per-child override columns so the parent dashboard's Settings
card can drive the kid's extension behaviour without changing the
global ``config.session_policy`` constants:

- ``children.max_extensions_per_session SMALLINT NULL``
  When ``NULL`` (default) the kid inherits the global
  :data:`config.session_policy.MAX_EXTENSIONS_PER_SESSION` cap. When
  set, the per-session cap in
  :func:`backend.routes.chat_routes.extend_session` honours this number
  instead of the global. Range 0..6 enforced at the API layer.

- ``children.allow_kid_extension_without_otp BOOLEAN NOT NULL DEFAULT
  true``. Today there is no OTP gate on
  ``POST /api/chat/extend-session`` — the kid extends with the JWT they
  already hold — so ``true`` matches today's behaviour. Persisting the
  field now gives a future "require parent re-auth before each
  extension" toggle a place to land without another migration.

Coordination note: this migration is intentionally additive on the
``children`` table only and chains directly off the prior
``phase9_session_extensions`` head. It does NOT touch any sibling-owned
table (``metric_events``, ``kid_feedback``, alerts).

Revision ID: phase9_child_extension_policy
Revises: phase9_session_extensions
Create Date: 2026-05-09
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "phase9_child_extension_policy"
down_revision = "phase9_session_extensions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "children",
        sa.Column(
            "max_extensions_per_session",
            sa.SmallInteger,
            nullable=True,
            comment=(
                "Per-child override for the global "
                "config.session_policy.MAX_EXTENSIONS_PER_SESSION cap. "
                "NULL = inherit global. Range 0..6 enforced at the PATCH layer."
            ),
        ),
    )
    op.add_column(
        "children",
        sa.Column(
            "allow_kid_extension_without_otp",
            sa.Boolean,
            nullable=False,
            server_default=sa.text("true"),
            comment=(
                "When false, a future revision can require parent re-auth "
                "before /api/chat/extend-session succeeds. Today there is no "
                "OTP gate on extensions, so true is the existing behaviour."
            ),
        ),
    )


def downgrade() -> None:
    op.drop_column("children", "allow_kid_extension_without_otp")
    op.drop_column("children", "max_extensions_per_session")
