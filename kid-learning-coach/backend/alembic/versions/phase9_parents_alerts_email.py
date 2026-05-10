"""Phase 9 follow-up — Footgun 1: persist parent's plaintext email under the KEK.

The alert dispatch path
(``services.auth_service._request_new_device_otp``,
``services.alert_service.send_report_ready_alert``) needs the parent's
plaintext email to deliver the email. Today the only source is an
in-process dict populated at parent login (``_LATEST_PARENT_EMAILS``).
On every backend restart that dict is empty; the dispatch logs
``delivered: false`` until the parent re-logs in.

This migration adds a single nullable column on ``parents``::

    alerts_email_encrypted BYTEA NULL

The column stores the parent's email as
``nonce(12) || ciphertext_with_tag`` under the server KEK
(``utils.crypto.encrypt_with_server_kek``). It is populated at signup
and overwritten on every successful ``verify_otp(purpose="login")``
(idempotent — handles email rotation cleanly).

Rows that pre-date this migration carry ``NULL`` until the parent's
next login, at which point the verify_otp path overwrites the column.
There is no backfill — the project does not store the parent's
plaintext email anywhere else, so a backfill is impossible AND
unnecessary (next login fixes it transparently). See HANDOFF.md.

Coordination
------------
Chains directly off ``phase9_child_extension_policy``. Touches only the
``parents`` table — additive, no data movement, instant in production.

Revision ID: phase9_parents_alerts_email
Revises: phase9_child_extension_policy
Create Date: 2026-05-09
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "phase9_parents_alerts_email"
down_revision = "phase9_child_extension_policy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "parents",
        sa.Column(
            "alerts_email_encrypted",
            sa.LargeBinary,
            nullable=True,
            comment=(
                "AES-256-GCM(parent.email) under the server KEK. Format: "
                "nonce(12) || ciphertext_with_tag. Populated at signup and "
                "on every successful verify_otp(purpose='login'). Survives "
                "process restarts; never logged or returned over the wire."
            ),
        ),
    )


def downgrade() -> None:
    op.drop_column("parents", "alerts_email_encrypted")
