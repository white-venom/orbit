"""alerts: the in-dashboard Alerts tab (table alerts)

Revision ID: 0020
Revises: 0019
Create Date: 2026-10-05 21:00:00

- alerts: one row per thing that needs a person's eye (rule, severity, status open | acked | resolved, a `key` that
  groups repeats, optional links to a device / room / branch / line / firewall, details, first and last seen, a count,
  and who acknowledged or resolved it). Rule on/off and severity changes are stored in app_settings ("alert_rules").
Downgrade drops the table.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "alerts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("rule", sa.String(48), nullable=False),
        sa.Column("severity", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("key", sa.String(160), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("device_id", sa.Integer(), nullable=True),
        sa.Column("room_id", sa.Integer(), nullable=True),
        sa.Column("branch_id", sa.Integer(), nullable=True),
        sa.Column("line_id", sa.Integer(), nullable=True),
        sa.Column("firewall_id", sa.Integer(), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("first_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("last_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("acked_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("acked_by", sa.String(64), nullable=True),
        sa.Column("ack_note", sa.String(500), nullable=True),
        sa.Column("resolved_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("resolved_by", sa.String(64), nullable=True),
        sa.Column("resolve_reason", sa.String(500), nullable=True),
        sa.Column("muted_until", app.timeutil.UTCDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alerts")),
    )
    op.create_index("ix_alerts_rule", "alerts", ["rule"])
    op.create_index("ix_alerts_status", "alerts", ["status"])
    op.create_index("ix_alerts_key", "alerts", ["key"])
    op.create_index("ix_alerts_device_id", "alerts", ["device_id"])
    op.create_index("ix_alerts_last_at", "alerts", ["last_at"])


def downgrade() -> None:
    op.drop_table("alerts")
