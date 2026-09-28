"""data used per device (NIC counters) and per site (firewall logs)

Revision ID: 0012
Revises: 0011
Create Date: 2026-09-28 16:00:00

- device_data_usage: bytes per device, network card and IST day, from the agent's net.if.in/out items in
  Zabbix (hourly trends + the current hour from history). All traffic of the card. Kept 400 days.
- site_usage: bytes per source (device, or an unknown IP with device_id 0), IST day and site, from the
  firewalls' traffic and web filter logs (syslog). Kept 90 days.
- syslog_cursors: how far the reader got in each syslog file, so a restart never counts a line twice.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "device_data_usage",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("interface", sa.String(length=128), nullable=False),
        sa.Column("ip", sa.String(length=64), nullable=True),
        sa.Column("cidr", sa.String(length=64), nullable=True),
        sa.Column("purpose", sa.String(length=20), nullable=True),
        sa.Column("rx_bytes", sa.BigInteger(), nullable=False),
        sa.Column("tx_bytes", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_device_data_usage_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_data_usage")),
        sa.UniqueConstraint("device_id", "day", "interface", name="uq_device_data_usage_day"),
    )
    with op.batch_alter_table("device_data_usage", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_device_data_usage_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_device_data_usage_day"), ["day"], unique=False)

    op.create_table(
        "site_usage",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("src_ip", sa.String(length=64), nullable=False),
        sa.Column("site", sa.String(length=255), nullable=False),
        sa.Column("app", sa.String(length=80), nullable=True),
        sa.Column("category", sa.String(length=80), nullable=True),
        sa.Column("firewall", sa.String(length=120), nullable=True),
        sa.Column("rx_bytes", sa.BigInteger(), nullable=False),
        sa.Column("tx_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sessions", sa.Integer(), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_site_usage")),
        sa.UniqueConstraint("day", "src_ip", "device_id", "site", name="uq_site_usage_day"),
    )
    with op.batch_alter_table("site_usage", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_site_usage_day"), ["day"], unique=False)
        batch_op.create_index(batch_op.f("ix_site_usage_device_id"), ["device_id"], unique=False)

    op.create_table(
        "syslog_cursors",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("path", sa.String(length=255), nullable=False),
        sa.Column("inode", sa.String(length=64), nullable=False),
        sa.Column("byte_offset", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_syslog_cursors")),
        sa.UniqueConstraint("path", name=op.f("uq_syslog_cursors_path")),
    )


def downgrade() -> None:
    op.drop_table("syslog_cursors")
    with op.batch_alter_table("site_usage", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_site_usage_device_id"))
        batch_op.drop_index(batch_op.f("ix_site_usage_day"))
    op.drop_table("site_usage")
    with op.batch_alter_table("device_data_usage", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_device_data_usage_day"))
        batch_op.drop_index(batch_op.f("ix_device_data_usage_device_id"))
    op.drop_table("device_data_usage")
