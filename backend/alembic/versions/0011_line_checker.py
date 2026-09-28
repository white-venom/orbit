"""trading lines: member, segments, and who pings them (check_method, check_device_id)

Revision ID: 0011
Revises: 0010
Create Date: 2026-09-28 10:00:00

- member: the trading member / broker network a line goes to (e.g. "Share India", "CNB Finwiz").
- segments: the exchanges the line carries (JSON list, e.g. ["NSE", "BSE", "MCX"]); filled from the
  single `exchange` of 0008.
- check_method: "agent" (a chosen PC/server on the trading network pings the IPs; the default, because
  the Orbit host can't reach the trading gateways) or "server" (Zabbix simple checks from the Orbit VM).
- check_device_id: the checker device for "agent".
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("lines", schema=None) as batch_op:
        batch_op.add_column(sa.Column("member", sa.String(length=80), nullable=True))
        batch_op.add_column(sa.Column("segments", sa.JSON(), nullable=False, server_default=sa.text("'[]'")))
        batch_op.add_column(sa.Column("check_method", sa.String(length=20), nullable=True))
        batch_op.add_column(sa.Column("check_device_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key("fk_lines_check_device_id_devices", "devices", ["check_device_id"], ["id"])
    lines = sa.table(
        "lines",
        sa.column("id", sa.Integer()),
        sa.column("kind", sa.String()),
        sa.column("exchange", sa.String()),
        sa.column("segments", sa.JSON()),
        sa.column("check_method", sa.String()),
    )
    bind = op.get_bind()
    for row_id, exchange in bind.execute(sa.select(lines.c.id, lines.c.exchange).where(lines.c.kind == "exchange")):
        segs = [exchange] if exchange in ("NSE", "BSE", "MCX", "NCDEX") else []
        bind.execute(lines.update().where(lines.c.id == row_id).values(segments=segs, check_method="agent"))


def downgrade() -> None:
    with op.batch_alter_table("lines", schema=None) as batch_op:
        batch_op.drop_constraint("fk_lines_check_device_id_devices", type_="foreignkey")
        batch_op.drop_column("check_device_id")
        batch_op.drop_column("check_method")
        batch_op.drop_column("segments")
        batch_op.drop_column("member")
