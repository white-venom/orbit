"""phase 2b: Orbit Setup install codes and enrollments, consent, PC details, work hours, app usage, PC events

Revision ID: 0015
Revises: 0014
Create Date: 2026-09-30 12:40:00

- install_codes: codes IT makes on the dashboard so Orbit Setup may install on a PC (only the SHA-256 is kept).
- enrollments: what Orbit Setup sent for a PC (alias, room, user, department, asset tag, notes, consent).
- devices: alias, assigned_user, department, asset_tag, consent_at / consent_by / consent_version.
- user_activity_days, app_usage_days: work hours and app usage per device, IST day and user (agent 0.2.4).
- device_events: USB devices plugged in, crashes, admin accounts added / removed.
- users.permissions: new rights that split existing ones get granted to whoever had the old one, so nobody loses
  anything: devices.manage -> + devices.install (install codes, installer downloads); power.control ->
  + power.schedule (power schedules). Downgrade removes the new rights.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

import app.timeutil

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# old right -> the new right split off it
SPLIT = {"devices.manage": "devices.install", "power.control": "power.schedule"}


def _as_list(value: Any) -> list[str]:
    if isinstance(value, str):  # a driver that hands JSON back as text
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return [str(v) for v in value] if isinstance(value, list) else []


def _rewrite_permissions(change: Any) -> None:
    users = sa.table("users", sa.column("id", sa.Integer()), sa.column("permissions", sa.JSON()))
    bind = op.get_bind()
    for user_id, raw in bind.execute(sa.select(users.c.id, users.c.permissions)).all():
        old = sorted(set(_as_list(raw)))
        new = sorted(change(set(old)))
        if new != old:
            bind.execute(users.update().where(users.c.id == user_id).values(permissions=new))


def upgrade() -> None:
    _rewrite_permissions(lambda have: have | {new for old, new in SPLIT.items() if old in have})

    op.create_table(
        "install_codes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("hint", sa.String(length=8), nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column("branch_id", sa.Integer(), nullable=True),
        sa.Column("room_id", sa.Integer(), nullable=True),
        sa.Column("max_uses", sa.Integer(), nullable=False),
        sa.Column("uses", sa.Integer(), nullable=False),
        sa.Column("expires_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("revoked", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("last_used_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.ForeignKeyConstraint(["branch_id"], ["branches.id"], name=op.f("fk_install_codes_branch_id_branches")),
        sa.ForeignKeyConstraint(["room_id"], ["rooms.id"], name=op.f("fk_install_codes_room_id_rooms")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_install_codes")),
        sa.UniqueConstraint("code_hash", name=op.f("uq_install_codes_code_hash")),
    )
    op.create_table(
        "app_usage_days",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("app", sa.String(length=128), nullable=False),
        sa.Column("app_title", sa.String(length=160), nullable=True),
        sa.Column("seconds", sa.Integer(), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_app_usage_days_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_usage_days")),
        sa.UniqueConstraint("device_id", "day", "username", "app", name="uq_app_usage_days"),
    )
    with op.batch_alter_table("app_usage_days", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_app_usage_days_app"), ["app"], unique=False)
        batch_op.create_index(batch_op.f("ix_app_usage_days_day"), ["day"], unique=False)
        batch_op.create_index(batch_op.f("ix_app_usage_days_device_id"), ["device_id"], unique=False)

    op.create_table(
        "device_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_device_events_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_events")),
        sa.UniqueConstraint("device_id", "key", name="uq_device_events_key"),
    )
    with op.batch_alter_table("device_events", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_device_events_at"), ["at"], unique=False)
        batch_op.create_index(batch_op.f("ix_device_events_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_device_events_kind"), ["kind"], unique=False)

    op.create_table(
        "enrollments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_key", sa.String(length=128), nullable=False),
        sa.Column("install_code_id", sa.Integer(), nullable=True),
        sa.Column("device_id", sa.Integer(), nullable=True),
        sa.Column("hostname", sa.String(length=128), nullable=False),
        sa.Column("alias", sa.String(length=64), nullable=False),
        sa.Column("branch_id", sa.Integer(), nullable=True),
        sa.Column("room_id", sa.Integer(), nullable=True),
        sa.Column("assigned_user", sa.String(length=120), nullable=True),
        sa.Column("department", sa.String(length=80), nullable=True),
        sa.Column("asset_tag", sa.String(length=64), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("consent_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("consent_by", sa.String(length=120), nullable=True),
        sa.Column("consent_version", sa.String(length=16), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["branch_id"], ["branches.id"], name=op.f("fk_enrollments_branch_id_branches")),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_enrollments_device_id_devices")),
        sa.ForeignKeyConstraint(
            ["install_code_id"], ["install_codes.id"], name=op.f("fk_enrollments_install_code_id_install_codes")
        ),
        sa.ForeignKeyConstraint(["room_id"], ["rooms.id"], name=op.f("fk_enrollments_room_id_rooms")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_enrollments")),
        sa.UniqueConstraint("device_key", name=op.f("uq_enrollments_device_key")),
    )
    with op.batch_alter_table("enrollments", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_enrollments_device_id"), ["device_id"], unique=False)

    op.create_table(
        "user_activity_days",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("first_active_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("last_active_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("active_seconds", sa.Integer(), nullable=False),
        sa.Column("idle_seconds", sa.Integer(), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_user_activity_days_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_activity_days")),
        sa.UniqueConstraint("device_id", "day", "username", name="uq_user_activity_days"),
    )
    with op.batch_alter_table("user_activity_days", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_user_activity_days_day"), ["day"], unique=False)
        batch_op.create_index(batch_op.f("ix_user_activity_days_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_user_activity_days_username"), ["username"], unique=False)

    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.add_column(sa.Column("alias", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("assigned_user", sa.String(length=120), nullable=True))
        batch_op.add_column(sa.Column("department", sa.String(length=80), nullable=True))
        batch_op.add_column(sa.Column("asset_tag", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("consent_at", app.timeutil.UTCDateTime(), nullable=True))
        batch_op.add_column(sa.Column("consent_by", sa.String(length=120), nullable=True))
        batch_op.add_column(sa.Column("consent_version", sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column("trading_pc", sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade() -> None:
    _rewrite_permissions(
        lambda have: (
            have
            - set(SPLIT.values())
            - {"messages.send", "updates.install", "reports.work_hours", "reports.app_usage", "reports.compliance"}
        )
    )
    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.drop_column("trading_pc")
        batch_op.drop_column("consent_version")
        batch_op.drop_column("consent_by")
        batch_op.drop_column("consent_at")
        batch_op.drop_column("asset_tag")
        batch_op.drop_column("department")
        batch_op.drop_column("assigned_user")
        batch_op.drop_column("alias")

    with op.batch_alter_table("user_activity_days", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_user_activity_days_username"))
        batch_op.drop_index(batch_op.f("ix_user_activity_days_device_id"))
        batch_op.drop_index(batch_op.f("ix_user_activity_days_day"))

    op.drop_table("user_activity_days")
    with op.batch_alter_table("enrollments", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_enrollments_device_id"))

    op.drop_table("enrollments")
    with op.batch_alter_table("device_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_device_events_kind"))
        batch_op.drop_index(batch_op.f("ix_device_events_device_id"))
        batch_op.drop_index(batch_op.f("ix_device_events_at"))

    op.drop_table("device_events")
    with op.batch_alter_table("app_usage_days", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_app_usage_days_device_id"))
        batch_op.drop_index(batch_op.f("ix_app_usage_days_day"))
        batch_op.drop_index(batch_op.f("ix_app_usage_days_app"))

    op.drop_table("app_usage_days")
    op.drop_table("install_codes")
