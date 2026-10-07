"""agent releases per platform: agent_versions.platform (windows | linux)

Revision ID: 0024
Revises: 0021
Create Date: 2026-10-07 12:00:00

- agent_versions.platform: "windows" (every existing row) or "linux" (the Linux agent's own signed update packages,
  agent/linux/updater/orbit_updater.py). The Linux agent has its own version line (0.1.x), so the unique key becomes
  (platform, version): the same number may exist once for Windows and once for Linux.
Downgrade removes the Linux versions (and their rollouts) first, then restores the old one-version key.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0024"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("agent_versions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("platform", sa.String(length=16), server_default="windows", nullable=False))
        batch_op.drop_constraint("uq_agent_versions_version", type_="unique")
        batch_op.create_unique_constraint("uq_agent_versions_platform_version", ["platform", "version"])


def downgrade() -> None:
    op.execute(
        "DELETE FROM agent_rollouts WHERE version_id IN (SELECT id FROM agent_versions WHERE platform = 'linux')"
    )
    op.execute("DELETE FROM agent_versions WHERE platform = 'linux'")
    with op.batch_alter_table("agent_versions", schema=None) as batch_op:
        batch_op.drop_constraint("uq_agent_versions_platform_version", type_="unique")
        batch_op.create_unique_constraint("uq_agent_versions_version", ["version"])
        batch_op.drop_column("platform")
