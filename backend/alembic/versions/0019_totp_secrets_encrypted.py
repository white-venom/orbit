"""2-step secrets stored encrypted: wider columns

Revision ID: 0019
Revises: 0018
Create Date: 2026-10-05 20:00:00

- users.totp_secret, users.totp_pending_secret: String(64) -> String(512). The 2-step (TOTP) secrets are stored
  encrypted with the app's secret box now (app/totp_secrets.py), and a Fernet token needs the room. Plain values from
  older versions are encrypted at the next start (main.py) or at the next successful check.
Downgrade: encrypted secrets would not fit, so they are cleared (users turn 2-step on again), then the columns narrow.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.alter_column("totp_secret", existing_type=sa.String(length=64), type_=sa.String(length=512))
        batch_op.alter_column("totp_pending_secret", existing_type=sa.String(length=64), type_=sa.String(length=512))


def downgrade() -> None:
    op.execute(sa.text("UPDATE users SET totp_secret = NULL, totp_enabled = false WHERE length(totp_secret) > 64"))
    op.execute(sa.text("UPDATE users SET totp_pending_secret = NULL WHERE length(totp_pending_secret) > 64"))
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.alter_column("totp_secret", existing_type=sa.String(length=512), type_=sa.String(length=64))
        batch_op.alter_column("totp_pending_secret", existing_type=sa.String(length=512), type_=sa.String(length=64))
