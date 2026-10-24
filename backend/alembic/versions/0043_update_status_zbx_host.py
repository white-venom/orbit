"""The Zabbix host name the PC's updater vouches for (O75 #4, rollout audit 22 Oct 2026)

Revision ID: 0043
Revises: 0042
Create Date: 2026-10-24 10:30:00

- agent_update_status.zbx_host: the "Hostname=" of the PC's Zabbix agent config, sent by the updater at its check-in
  (an updater that sends it). With the "zbx_unique" vouch the Zabbix sync moves the device to exactly that host.
  Empty for every PC today (no data change).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("agent_update_status") as batch:
        batch.add_column(sa.Column("zbx_host", sa.String(length=128), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("agent_update_status") as batch:
        batch.drop_column("zbx_host")
