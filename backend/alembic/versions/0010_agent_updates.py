"""agent auto-update: agent_versions, agent_rollouts, agent_update_status

Revision ID: 0010
Revises: 0009
Create Date: 2026-09-25 22:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_versions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("built_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("published_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("published_by", sa.String(length=64), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("file_count", sa.Integer(), nullable=False),
        sa.Column("package_file", sa.String(length=128), nullable=False),
        sa.Column("package_sha256", sa.String(length=64), nullable=False),
        sa.Column("package_size", sa.Integer(), nullable=False),
        sa.Column("manifest_sha256", sa.String(length=64), nullable=False),
        sa.Column("key_id", sa.String(length=32), nullable=False),
        sa.Column("min_installer_version", sa.String(length=32), nullable=False),
        sa.Column("source_commit", sa.String(length=64), nullable=True),
        sa.Column("rollback_issued_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("rollback_expires_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("demo", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_versions")),
        sa.UniqueConstraint("version", name=op.f("uq_agent_versions_version")),
    )
    op.create_table(
        "agent_rollouts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("version_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("target", sa.String(length=16), nullable=False),
        sa.Column("target_ids", sa.JSON(), nullable=False),
        sa.Column("percent", sa.Integer(), nullable=False),
        sa.Column("paused", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"], ["agent_versions.id"], name=op.f("fk_agent_rollouts_version_id_agent_versions")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_rollouts")),
    )
    with op.batch_alter_table("agent_rollouts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_agent_rollouts_version_id"), ["version_id"], unique=False)
    op.create_table(
        "agent_update_status",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("secret_hash", sa.String(length=64), nullable=True),
        sa.Column("reported_version", sa.String(length=32), nullable=True),
        sa.Column("target_version", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=True),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("last_check_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("last_report_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("identity_mismatch_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("last_ip", sa.String(length=64), nullable=False),
        sa.Column("checks", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_agent_update_status_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_update_status")),
        sa.UniqueConstraint("device_id", name=op.f("uq_agent_update_status_device_id")),
    )


def downgrade() -> None:
    op.drop_table("agent_update_status")
    with op.batch_alter_table("agent_rollouts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_agent_rollouts_version_id"))
    op.drop_table("agent_rollouts")
    op.drop_table("agent_versions")
