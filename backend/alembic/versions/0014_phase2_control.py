"""phase 2 control: MeshCentral nodes, control jobs, script and software library, power schedules, screenshots

Revision ID: 0014
Revises: 0013
Create Date: 2026-09-30 10:00:00

- mesh_nodes: MeshCentral devices as last seen by the MeshCentral sync (linked to Orbit devices only through the
  node id the Orbit agent reports).
- control_jobs + control_job_targets: every control action (power, script, install, screenshot) and its result
  per device.
- scripts, software_packages: the library super admins keep.
- power_schedules: scheduled shutdown / restart per group.
- screenshots: pictures of user sessions (kept a short time).
- app_settings: small dashboard settings (e.g. the consent mode for remote sessions).
- devices.power_protect: "never switch off".
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.add_column(sa.Column("power_protect", sa.Boolean(), server_default=sa.false(), nullable=False))

    op.create_table(
        "mesh_nodes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("node_id", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("mesh_id", sa.String(length=128), nullable=True),
        sa.Column("online", sa.Boolean(), nullable=False),
        sa.Column("last_connect_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("last_address", sa.String(length=64), nullable=True),
        sa.Column("os_desc", sa.String(length=255), nullable=True),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mesh_nodes")),
        sa.UniqueConstraint("node_id", name=op.f("uq_mesh_nodes_node_id")),
    )

    op.create_table(
        "power_schedules",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("time_ist", sa.String(length=5), nullable=False),
        sa.Column("days", sa.JSON(), nullable=False),
        sa.Column("target", sa.String(length=16), nullable=False),
        sa.Column("target_ids", sa.JSON(), nullable=False),
        sa.Column("exclude_device_ids", sa.JSON(), nullable=False),
        sa.Column("warn_minutes", sa.Integer(), nullable=False),
        sa.Column("skip_if_user_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("last_run_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_power_schedules")),
    )

    op.create_table(
        "control_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("forced", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_by_id", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("schedule_id", sa.Integer(), nullable=True),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("started_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("finished_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("expires_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["schedule_id"], ["power_schedules.id"], name=op.f("fk_control_jobs_schedule_id_power_schedules")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_control_jobs")),
    )
    with op.batch_alter_table("control_jobs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_control_jobs_kind"), ["kind"], unique=False)
        batch_op.create_index(batch_op.f("ix_control_jobs_status"), ["status"], unique=False)
        batch_op.create_index(batch_op.f("ix_control_jobs_schedule_id"), ["schedule_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_control_jobs_created_at"), ["created_at"], unique=False)

    op.create_table(
        "control_job_targets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=True),
        sa.Column("output", sa.Text(), nullable=True),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=True),
        sa.Column("started_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("finished_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["job_id"], ["control_jobs.id"], name=op.f("fk_control_job_targets_job_id_control_jobs")
        ),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_control_job_targets_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_control_job_targets")),
        sa.UniqueConstraint("job_id", "device_id", name="uq_control_job_targets_device"),
    )
    with op.batch_alter_table("control_job_targets", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_control_job_targets_job_id"), ["job_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_control_job_targets_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_control_job_targets_status"), ["status"], unique=False)
        batch_op.create_index(batch_op.f("ix_control_job_targets_token_hash"), ["token_hash"], unique=False)

    op.create_table(
        "scripts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("shell", sa.String(length=16), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("run_as", sa.String(length=16), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("updated_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scripts")),
        sa.UniqueConstraint("name", name=op.f("uq_scripts_name")),
    )

    op.create_table(
        "software_packages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("stored_name", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("install_args", sa.String(length=500), nullable=False),
        sa.Column("detect_name", sa.String(length=255), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_software_packages")),
        sa.UniqueConstraint("name", "version", name="uq_software_packages_name_version"),
    )
    with op.batch_alter_table("software_packages", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_software_packages_sha256"), ["sha256"], unique=False)

    op.create_table(
        "screenshots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=True),
        sa.Column("session_id", sa.Integer(), nullable=True),
        sa.Column("username", sa.String(length=128), nullable=True),
        sa.Column("taken_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("taken_by", sa.String(length=64), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("mime", sa.String(length=32), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_screenshots_device_id_devices")),
        sa.ForeignKeyConstraint(["job_id"], ["control_jobs.id"], name=op.f("fk_screenshots_job_id_control_jobs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_screenshots")),
    )
    with op.batch_alter_table("screenshots", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_screenshots_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_screenshots_job_id"), ["job_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_screenshots_taken_at"), ["taken_at"], unique=False)

    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", sa.JSON(), nullable=True),
        sa.Column("updated_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_app_settings")),
    )


def downgrade() -> None:
    op.drop_table("app_settings")
    with op.batch_alter_table("screenshots", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_screenshots_taken_at"))
        batch_op.drop_index(batch_op.f("ix_screenshots_job_id"))
        batch_op.drop_index(batch_op.f("ix_screenshots_device_id"))
    op.drop_table("screenshots")
    with op.batch_alter_table("software_packages", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_software_packages_sha256"))
    op.drop_table("software_packages")
    op.drop_table("scripts")
    with op.batch_alter_table("control_job_targets", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_control_job_targets_token_hash"))
        batch_op.drop_index(batch_op.f("ix_control_job_targets_status"))
        batch_op.drop_index(batch_op.f("ix_control_job_targets_device_id"))
        batch_op.drop_index(batch_op.f("ix_control_job_targets_job_id"))
    op.drop_table("control_job_targets")
    with op.batch_alter_table("control_jobs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_control_jobs_created_at"))
        batch_op.drop_index(batch_op.f("ix_control_jobs_schedule_id"))
        batch_op.drop_index(batch_op.f("ix_control_jobs_status"))
        batch_op.drop_index(batch_op.f("ix_control_jobs_kind"))
    op.drop_table("control_jobs")
    op.drop_table("power_schedules")
    op.drop_table("mesh_nodes")
    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.drop_column("power_protect")
