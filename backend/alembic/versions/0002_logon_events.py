"""logon events (login history, req 24)

Revision ID: 0002
Revises: 0001
Create Date: 2026-09-25 12:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import app.timeutil

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "logon_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("event", sa.String(length=16), nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("domain", sa.String(length=128), nullable=True),
        sa.Column("logon_type", sa.Integer(), nullable=True),
        sa.Column("source_ip", sa.String(length=64), nullable=True),
        sa.Column("source_host", sa.String(length=128), nullable=True),
        sa.Column("logon_id", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_logon_events_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_logon_events")),
        sa.UniqueConstraint("device_id", "at", "event", "username", "logon_id", name="uq_logon_events_dedup"),
    )
    with op.batch_alter_table("logon_events", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_logon_events_at"), ["at"], unique=False)
        batch_op.create_index(batch_op.f("ix_logon_events_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_logon_events_username"), ["username"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("logon_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_logon_events_username"))
        batch_op.drop_index(batch_op.f("ix_logon_events_device_id"))
        batch_op.drop_index(batch_op.f("ix_logon_events_at"))

    op.drop_table("logon_events")
