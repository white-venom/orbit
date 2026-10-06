"""PC placement: room IP ranges, room kind, placement state and history

Revision ID: 0021
Revises: 0020
Create Date: 2026-10-05 22:00:00

- room_ip_ranges: IPv4 ranges (first to last address) that belong to one room ("add IPs room wise"); ranges of
  different rooms never overlap (the API refuses it).
- rooms.kind: office | trading | server | other (default office). A PC that is not a trading PC must not be used for
  trading outside a trading room, above all in a server room (app/placement.py).
- device_placement: one row per checked PC: the baseline (how it looked when last known in place), the last
  observation, status ok | possible_move | moved | role_misuse | unknown, confidence, plain-English evidence, the
  "2 checks in a row" counter, snooze and "move it back" requests.
- placement_history: what happened (detected, resolved, move back asked, room changed, snoozed, re-baselined, wrong
  role), with who did it.
Downgrade drops the tables and the column.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import app.timeutil

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("rooms", schema=None) as batch_op:
        batch_op.add_column(sa.Column("kind", sa.String(length=20), server_default="office", nullable=False))

    op.create_table(
        "room_ip_ranges",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("room_id", sa.Integer(), nullable=False),
        sa.Column("start_ip", sa.String(length=45), nullable=False),
        sa.Column("end_ip", sa.String(length=45), nullable=False),
        sa.Column("label", sa.String(length=80), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["room_id"], ["rooms.id"], name=op.f("fk_room_ip_ranges_room_id_rooms")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_room_ip_ranges")),
    )
    with op.batch_alter_table("room_ip_ranges", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_room_ip_ranges_room_id"), ["room_id"], unique=False)

    op.create_table(
        "device_placement",
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("baseline", sa.JSON(), nullable=True),
        sa.Column("baseline_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("observed", sa.JSON(), nullable=True),
        sa.Column("observed_room_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("confidence", sa.Integer(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("mismatch_streak", sa.Integer(), nullable=False),
        sa.Column("first_mismatch_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("last_checked_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("snooze_until", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("snooze_reason", sa.String(length=200), nullable=True),
        sa.Column("snoozed_by", sa.String(length=64), nullable=True),
        sa.Column("move_back_requested_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("move_back_requested_by", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_device_placement_device_id_devices")),
        sa.PrimaryKeyConstraint("device_id", name=op.f("pk_device_placement")),
    )
    with op.batch_alter_table("device_placement", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_device_placement_status"), ["status"], unique=False)

    op.create_table(
        "placement_history",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("from_room_id", sa.Integer(), nullable=True),
        sa.Column("to_room_id", sa.Integer(), nullable=True),
        sa.Column("by_user", sa.String(length=64), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_placement_history_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_placement_history")),
    )
    with op.batch_alter_table("placement_history", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_placement_history_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_placement_history_at"), ["at"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("placement_history", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_placement_history_at"))
        batch_op.drop_index(batch_op.f("ix_placement_history_device_id"))
    op.drop_table("placement_history")
    with op.batch_alter_table("device_placement", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_device_placement_status"))
    op.drop_table("device_placement")
    with op.batch_alter_table("room_ip_ranges", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_room_ip_ranges_room_id"))
    op.drop_table("room_ip_ranges")
    with op.batch_alter_table("rooms", schema=None) as batch_op:
        batch_op.drop_column("kind")
