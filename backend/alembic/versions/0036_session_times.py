"""The PC Helper's session times on an RDP session

Revision ID: 0036
Revises: 0035
Create Date: 2026-10-15 12:00:00

Request 108: rdp_sessions.connect_at, disconnect_at, last_input_at (all nullable), so the sessions list can say
"Connected for ..." or "Last used ...". Null for sessions an older agent reported. Downgrade drops the columns.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import app.timeutil

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ("connect_at", "disconnect_at", "last_input_at")


def upgrade() -> None:
    with op.batch_alter_table("rdp_sessions", schema=None) as batch_op:
        for name in COLUMNS:
            batch_op.add_column(sa.Column(name, app.timeutil.UTCDateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("rdp_sessions", schema=None) as batch_op:
        for name in COLUMNS:
            batch_op.drop_column(name)