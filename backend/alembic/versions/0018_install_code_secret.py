"""install codes can be shown again: the code kept encrypted

Revision ID: 0018
Revises: 0017
Create Date: 2026-10-05 19:30:00

- install_codes.code_secret: the code, encrypted with the app's secret box (Fernet, ORBIT_ENCRYPTION_KEY), so the
  people who may see a code can show it again on Admin > Install codes ("Show code", after "Confirm it's you",
  audited as install_code.reveal). Codes made before this migration stay NULL: only their SHA-256 exists, so they
  can't be shown again ("make a new code").
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("install_codes", schema=None) as batch_op:
        batch_op.add_column(sa.Column("code_secret", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("install_codes", schema=None) as batch_op:
        batch_op.drop_column("code_secret")
