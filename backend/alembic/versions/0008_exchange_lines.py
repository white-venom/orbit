"""exchange lines: lines.exchange, probe_ips, latency_threshold_ms, market_hours, pair_group, pair_role;
kind "leased" becomes "internet"

Revision ID: 0008
Revises: 0007
Create Date: 2026-09-25 22:00:00

Line kinds are now exchange | internet | broadband. Existing "leased" rows (internet leased lines) are
renamed to "internet". The API still accepts "leased" on input and stores it as "internet".
Downgrade maps "internet" and "exchange" back to "leased" (the exchange fields are dropped).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("lines", schema=None) as batch_op:
        batch_op.add_column(sa.Column("exchange", sa.String(length=20), nullable=True))
        batch_op.add_column(sa.Column("probe_ips", sa.JSON(), nullable=False, server_default=sa.text("'[]'")))
        batch_op.add_column(sa.Column("latency_threshold_ms", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("market_hours", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("pair_group", sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column("pair_role", sa.String(length=20), nullable=True))
    op.execute("UPDATE lines SET kind = 'internet' WHERE kind = 'leased'")


def downgrade() -> None:
    op.execute("UPDATE lines SET kind = 'leased' WHERE kind IN ('internet', 'exchange')")
    with op.batch_alter_table("lines", schema=None) as batch_op:
        batch_op.drop_column("pair_role")
        batch_op.drop_column("pair_group")
        batch_op.drop_column("market_hours")
        batch_op.drop_column("latency_threshold_ms")
        batch_op.drop_column("probe_ips")
        batch_op.drop_column("exchange")
