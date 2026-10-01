"""Orbit Setup binds an enrollment to the PC's update identity; installer downloads per code in the database

Revision ID: 0016
Revises: 0015
Create Date: 2026-10-01 18:00:00

Security review 2026-10-01 (B1, B2, B6):
- enrollments.identity_hash: SHA-256 of the update identity (update-id.txt) the PC sent with its enrollment. The
  enrollment reaches the device only when that identity is the device's (or claims it while the device has none).
  Existing rows stay NULL (sent by Orbit Setup 0.2.5, before identities were sent).
- install_codes.downloads: installer package downloads with the code (at most max_uses x 3), so the limit survives
  a restart or deploy (it was kept in memory). Existing codes start at 0.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("enrollments", schema=None) as batch_op:
        batch_op.add_column(sa.Column("identity_hash", sa.String(length=64), nullable=True))
    with op.batch_alter_table("install_codes", schema=None) as batch_op:
        batch_op.add_column(sa.Column("downloads", sa.Integer(), server_default="0", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("install_codes", schema=None) as batch_op:
        batch_op.drop_column("downloads")
    with op.batch_alter_table("enrollments", schema=None) as batch_op:
        batch_op.drop_column("identity_hash")
