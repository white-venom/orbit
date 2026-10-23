"""Server errors, grouped (request 149)

Revision ID: 0040
Revises: 0039
Create Date: 2026-10-23 12:00:00

- server_errors: one row per kind of server error (app/server_errors.py): the fingerprint, type, message, top Orbit
  code frame, the last traceback and the last request's method and path, count, first and last seen, open / resolved,
  and the per-minute counts of the last hour. Admin > Server errors shows them.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "server_errors",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("exc_type", sa.String(length=200), nullable=False),
        sa.Column("message", sa.String(length=1000), nullable=False),
        sa.Column("location", sa.String(length=300), nullable=False),
        sa.Column("logger", sa.String(length=100), nullable=True),
        sa.Column("method", sa.String(length=10), nullable=True),
        sa.Column("path", sa.String(length=300), nullable=True),
        sa.Column("traceback", sa.Text(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("first_seen", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("last_seen", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("resolved_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("resolved_by", sa.String(length=64), nullable=True),
        sa.Column("recent", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_server_errors")),
        sa.UniqueConstraint("fingerprint", name=op.f("uq_server_errors_fingerprint")),
    )
    op.create_index(op.f("ix_server_errors_last_seen"), "server_errors", ["last_seen"], unique=False)
    op.create_index(op.f("ix_server_errors_status"), "server_errors", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_server_errors_status"), table_name="server_errors")
    op.drop_index(op.f("ix_server_errors_last_seen"), table_name="server_errors")
    op.drop_table("server_errors")
