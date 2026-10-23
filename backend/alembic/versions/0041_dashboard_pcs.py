"""Dashboard PCs (request 152)

Revision ID: 0041
Revises: 0040
Create Date: 2026-10-23 15:00:00

- dashboard_pcs: one row per PC set as a "Dashboard PC" (app/dashboard_pcs.py): on / off, the state Orbit reached
  (waiting / ready / failed / off), what the PC said, the staff member it was set for, who set it and
  when, the last try.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dashboard_pcs",
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("on", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("detail", sa.String(length=400), nullable=True),
        sa.Column("for_user_id", sa.Integer(), nullable=True),
        sa.Column("for_username", sa.String(length=64), nullable=True),
        sa.Column("set_by", sa.String(length=64), nullable=True),
        sa.Column("set_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("tried_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("done_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["device_id"], ["devices.id"], name=op.f("fk_dashboard_pcs_device_id_devices"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("device_id", name=op.f("pk_dashboard_pcs")),
    )
    op.create_index(op.f("ix_dashboard_pcs_state"), "dashboard_pcs", ["state"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_dashboard_pcs_state"), table_name="dashboard_pcs")
    op.drop_table("dashboard_pcs")
