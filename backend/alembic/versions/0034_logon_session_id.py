"""The Windows session of a lock / unlock

Revision ID: 0034
Revises: 0031
Create Date: 2026-10-14 12:00:00

- logon_events.session_id: the Windows session (Security 4800 / 4801 carry it) of a lock or unlock, so the Users tab
  says "Locked" for that one session (two sessions of one user on an RDP server are told apart). Null for every other
  event and for events from older agents (then the user is matched, as before).
Downgrade drops the column.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("logon_events", schema=None) as batch_op:
        batch_op.add_column(sa.Column("session_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("logon_events", schema=None) as batch_op:
        batch_op.drop_column("session_id")
