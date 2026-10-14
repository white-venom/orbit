"""automatic agent updates: agent_auto_runs + agent_rollouts.auto_run_id (T1b)

Revision ID: 0031
Revises: 0026
Create Date: 2026-10-13 12:00:00

- agent_auto_runs: one automatic rollout of one version per platform (app/agent_auto.py): its stage (pilot | quarter
  | all), status (running | paused | done | stopped | replaced), when it and its stage started, why it paused, the
  failures a super admin accepted, and a short history.
- agent_rollouts.auto_run_id: the run that made a rollout row (null = made by a super admin). Existing rows keep null.
Downgrade deletes the rollouts the automatic runs made, then drops the column and the table.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0031"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_auto_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("version_id", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("started_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("stage_started_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("finished_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("paused_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("pause_reason", sa.String(length=500), nullable=True),
        sa.Column("paused_by", sa.String(length=64), nullable=True),
        sa.Column("accepted_failures", sa.JSON(), nullable=False),
        sa.Column("history", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"], ["agent_versions.id"], name=op.f("fk_agent_auto_runs_version_id_agent_versions")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_auto_runs")),
    )
    op.create_index(op.f("ix_agent_auto_runs_version_id"), "agent_auto_runs", ["version_id"], unique=False)
    op.create_index(op.f("ix_agent_auto_runs_status"), "agent_auto_runs", ["status"], unique=False)
    with op.batch_alter_table("agent_rollouts", schema=None) as batch_op:
        batch_op.add_column(sa.Column("auto_run_id", sa.Integer(), nullable=True))
        batch_op.create_index(batch_op.f("ix_agent_rollouts_auto_run_id"), ["auto_run_id"], unique=False)
        batch_op.create_foreign_key(
            batch_op.f("fk_agent_rollouts_auto_run_id_agent_auto_runs"), "agent_auto_runs", ["auto_run_id"], ["id"]
        )


def downgrade() -> None:
    op.execute("DELETE FROM agent_rollouts WHERE auto_run_id IS NOT NULL")
    with op.batch_alter_table("agent_rollouts", schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f("fk_agent_rollouts_auto_run_id_agent_auto_runs"), type_="foreignkey")
        batch_op.drop_index(batch_op.f("ix_agent_rollouts_auto_run_id"))
        batch_op.drop_column("auto_run_id")
    op.drop_index(op.f("ix_agent_auto_runs_status"), table_name="agent_auto_runs")
    op.drop_index(op.f("ix_agent_auto_runs_version_id"), table_name="agent_auto_runs")
    op.drop_table("agent_auto_runs")
