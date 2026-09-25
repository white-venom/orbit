"""devices.serves_branch_id / serves_room_id ("RDP server serves a branch")

Revision ID: 0007
Revises: 0004
Create Date: 2026-09-25 19:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.add_column(sa.Column("serves_branch_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("serves_room_id", sa.Integer(), nullable=True))
        batch_op.create_index("ix_devices_serves_branch_id", ["serves_branch_id"], unique=False)
        batch_op.create_foreign_key("fk_devices_serves_branch_id_branches", "branches", ["serves_branch_id"], ["id"])
        batch_op.create_foreign_key("fk_devices_serves_room_id_rooms", "rooms", ["serves_room_id"], ["id"])


def downgrade() -> None:
    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.drop_constraint("fk_devices_serves_room_id_rooms", type_="foreignkey")
        batch_op.drop_constraint("fk_devices_serves_branch_id_branches", type_="foreignkey")
        batch_op.drop_index("ix_devices_serves_branch_id")
        batch_op.drop_column("serves_room_id")
        batch_op.drop_column("serves_branch_id")
