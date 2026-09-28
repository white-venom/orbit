"""networks.purpose (trading LAN: no internet expected) and devices.type_guess / type_guess_reason

Revision ID: 0009
Revises: 0008
Create Date: 2026-09-25 22:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing networks become "office" (internet expected), which is how Orbit treated them so far.
    with op.batch_alter_table("networks", schema=None) as batch_op:
        batch_op.add_column(sa.Column("purpose", sa.String(length=20), nullable=False, server_default="office"))
    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.add_column(sa.Column("type_guess", sa.String(length=20), nullable=True))
        batch_op.add_column(sa.Column("type_guess_reason", sa.String(length=160), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.drop_column("type_guess_reason")
        batch_op.drop_column("type_guess")
    with op.batch_alter_table("networks", schema=None) as batch_op:
        batch_op.drop_column("purpose")
