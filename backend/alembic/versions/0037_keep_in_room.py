"""Keep in this room, per PC

Revision ID: 0037
Revises: 0036
Create Date: 2026-10-15 14:00:00

Request 102: devices.keep_in_room (false by default), keep_in_room_by and keep_in_room_at (nullable). A PC with the flag
stays in its room whatever its IP and is never flagged as in the wrong room. Downgrade drops the columns.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import app.timeutil

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.add_column(sa.Column("keep_in_room", sa.Boolean(), server_default=sa.false(), nullable=False))
        batch_op.add_column(sa.Column("keep_in_room_by", sa.String(length=80), nullable=True))
        batch_op.add_column(sa.Column("keep_in_room_at", app.timeutil.UTCDateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.drop_column("keep_in_room_at")
        batch_op.drop_column("keep_in_room_by")
        batch_op.drop_column("keep_in_room")
