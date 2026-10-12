"""Website lists in restriction exceptions

Revision ID: 0026
Revises: 0025
Create Date: 2026-10-07 10:00:00

- restriction_exceptions.sites: the website list of a per-PC exception of the `websites` setting (the same way
  `ssids` carries the Wi-Fi names). Existing rows get an empty list. Profiles keep their lists inside their
  settings JSON, so they need no change.
Downgrade drops the column.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("restriction_exceptions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("sites", sa.JSON(), server_default="[]", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("restriction_exceptions", schema=None) as batch_op:
        batch_op.drop_column("sites")
