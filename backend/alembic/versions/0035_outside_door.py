"""the outside door: door_certificates, door_devices, door_blocks, door_attempts

Revision ID: 0035
Revises: 0026
Create Date: 2026-10-14 12:00:00

Request 71 (app/door.py, app/door_models.py, docs/setup/outside-door-safety.md):
- door_certificates: the client certificate Orbit signed for each PC that uses the outside door (port 8444).
- door_devices: PCs an admin cut off with Revoke (no new certificate until "Allow again").
- door_blocks: addresses refused for a while after repeated refused attempts.
- door_attempts: refused attempts per address, reason and hour.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import app.timeutil

revision: str = "0035"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "door_certificates",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("serial", sa.String(length=48), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("device_key", sa.String(length=128), nullable=False),
        sa.Column("for_device_id", sa.Integer(), nullable=True),
        sa.Column("had_device", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("identity_hash", sa.String(length=64), nullable=False),
        sa.Column("hostname", sa.String(length=128), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("key_type", sa.String(length=24), nullable=False),
        sa.Column("not_before", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("not_after", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("issued_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("issued_ip", sa.String(length=64), nullable=False),
        sa.Column("revoked_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("revoked_reason", sa.String(length=255), nullable=True),
        sa.Column("revoked_by", sa.String(length=64), nullable=True),
        sa.Column("last_used_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("last_ip", sa.String(length=64), nullable=True),
        sa.Column("uses", sa.Integer(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(
            ["for_device_id"],
            ["devices.id"],
            name=op.f("fk_door_certificates_for_device_id_devices"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_door_certificates")),
        sa.UniqueConstraint("fingerprint", name=op.f("uq_door_certificates_fingerprint")),
        sa.UniqueConstraint("serial", name=op.f("uq_door_certificates_serial")),
    )
    with op.batch_alter_table("door_certificates", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_door_certificates_device_key"), ["device_key"], unique=False)
        batch_op.create_index(batch_op.f("ix_door_certificates_for_device_id"), ["for_device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_door_certificates_not_after"), ["not_after"], unique=False)
        batch_op.create_index(batch_op.f("ix_door_certificates_revoked_at"), ["revoked_at"], unique=False)

    op.create_table(
        "door_devices",
        sa.Column("device_key", sa.String(length=128), nullable=False),
        sa.Column("blocked", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("blocked_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("blocked_by", sa.String(length=64), nullable=True),
        sa.Column("blocked_reason", sa.String(length=255), nullable=True),
        sa.Column("allowed_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("allowed_by", sa.String(length=64), nullable=True),
        sa.Column("last_refused_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("device_key", name=op.f("pk_door_devices")),
    )

    op.create_table(
        "door_blocks",
        sa.Column("ip", sa.String(length=64), nullable=False),
        sa.Column("blocked_until", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column("times", sa.Integer(), nullable=False),
        sa.Column("first_blocked_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("last_blocked_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("unblocked_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("unblocked_by", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("ip", name=op.f("pk_door_blocks")),
    )
    with op.batch_alter_table("door_blocks", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_door_blocks_blocked_until"), ["blocked_until"], unique=False)

    op.create_table(
        "door_attempts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("ip", sa.String(length=64), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("hour", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("first_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("last_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_door_attempts")),
        sa.UniqueConstraint("ip", "reason", "hour", name="uq_door_attempts_ip_reason_hour"),
    )
    with op.batch_alter_table("door_attempts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_door_attempts_hour"), ["hour"], unique=False)
        batch_op.create_index(batch_op.f("ix_door_attempts_ip"), ["ip"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("door_attempts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_door_attempts_ip"))
        batch_op.drop_index(batch_op.f("ix_door_attempts_hour"))
    op.drop_table("door_attempts")
    with op.batch_alter_table("door_blocks", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_door_blocks_blocked_until"))
    op.drop_table("door_blocks")
    op.drop_table("door_devices")
    with op.batch_alter_table("door_certificates", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_door_certificates_revoked_at"))
        batch_op.drop_index(batch_op.f("ix_door_certificates_not_after"))
        batch_op.drop_index(batch_op.f("ix_door_certificates_for_device_id"))
        batch_op.drop_index(batch_op.f("ix_door_certificates_device_key"))
    op.drop_table("door_certificates")
