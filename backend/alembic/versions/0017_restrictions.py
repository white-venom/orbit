"""phase 3 restrictions: profiles, assignments, exceptions, unlocks, reported states, blocked activity

Revision ID: 0017
Revises: 0016
Create Date: 2026-10-04 12:00:00

- restriction_profiles: named sets of settings (mode off / report / enforce + value per setting).
- restriction_assignments: default / RDP hosts / branch / room / device -> profile (most specific wins).
- restriction_exceptions: one setting of one device that differs from its profile.
- restriction_unlocks: a setting off on one device until a time, with the reason (ended early: ended_at).
- restriction_device_status, restriction_states, restriction_state_changes: what agent 0.3.0 reports in
  orbit.policy, per device and per setting, and the history of state changes (drift history);
  restriction_device_status.silent_at: Orbit flagged the agent as silent after a drift (cleared by the next report).
- restriction_blocked: USB drives and programs the agent blocked (or would have blocked in report mode).
- restriction_request_tokens, restriction_requests: "Ask IT for USB access" from the tray icon (the token's hashes
  per device; the requests, approved into an unlock or declined).
The default profiles are made by the backend on its first start (app/restrictions.py ensure_defaults), all in
report mode. Downgrade drops the tables and removes the three restriction rights from staff accounts.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

import app.timeutil

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RIGHTS = {"restrictions.view", "restrictions.assign", "restrictions.unlock"}


def _as_list(value: Any) -> list[str]:
    if isinstance(value, str):  # a driver that hands JSON back as text
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return [str(v) for v in value] if isinstance(value, list) else []


def upgrade() -> None:
    op.create_table(
        "restriction_profiles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("updated_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restriction_profiles")),
        sa.UniqueConstraint("name", name=op.f("uq_restriction_profiles_name")),
    )
    op.create_table(
        "restriction_assignments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("target", sa.String(length=16), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("updated_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["restriction_profiles.id"],
            name=op.f("fk_restriction_assignments_profile_id_restriction_profiles"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restriction_assignments")),
        sa.UniqueConstraint("target", "target_id", name="uq_restriction_assignments_target"),
    )
    with op.batch_alter_table("restriction_assignments", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_restriction_assignments_profile_id"), ["profile_id"], unique=False)

    op.create_table(
        "restriction_blocked",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("setting", sa.String(length=32), nullable=False),
        sa.Column("what", sa.String(length=255), nullable=False),
        sa.Column("would", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_restriction_blocked_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restriction_blocked")),
        sa.UniqueConstraint("device_id", "key", name="uq_restriction_blocked_key"),
    )
    with op.batch_alter_table("restriction_blocked", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_restriction_blocked_at"), ["at"], unique=False)
        batch_op.create_index(batch_op.f("ix_restriction_blocked_device_id"), ["device_id"], unique=False)

    op.create_table(
        "restriction_device_status",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("agent_version", sa.String(length=32), nullable=True),
        sa.Column("edition", sa.String(length=64), nullable=True),
        sa.Column("policy_version", sa.String(length=16), nullable=False),
        sa.Column("fetched_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("applied_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("paused", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("usb_devices", sa.JSON(), nullable=False),
        sa.Column("errors", sa.JSON(), nullable=False),
        sa.Column("checked_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("last_fetch_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("served_version", sa.String(length=16), nullable=True),
        sa.Column("silent_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["device_id"], ["devices.id"], name=op.f("fk_restriction_device_status_device_id_devices")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restriction_device_status")),
        sa.UniqueConstraint("device_id", name=op.f("uq_restriction_device_status_device_id")),
    )
    op.create_table(
        "restriction_exceptions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("setting", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("value", sa.String(length=32), nullable=False),
        sa.Column("ssids", sa.JSON(), nullable=False),
        sa.Column("note", sa.String(length=255), nullable=False),
        sa.Column("until", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["device_id"], ["devices.id"], name=op.f("fk_restriction_exceptions_device_id_devices")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restriction_exceptions")),
        sa.UniqueConstraint("device_id", "setting", name="uq_restriction_exceptions_setting"),
    )
    with op.batch_alter_table("restriction_exceptions", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_restriction_exceptions_device_id"), ["device_id"], unique=False)

    op.create_table(
        "restriction_state_changes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("setting", sa.String(length=32), nullable=False),
        sa.Column("at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("from_state", sa.String(length=20), nullable=True),
        sa.Column("to_state", sa.String(length=20), nullable=False),
        sa.Column("required", sa.String(length=64), nullable=True),
        sa.Column("actual", sa.String(length=64), nullable=True),
        sa.Column("detail", sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(
            ["device_id"], ["devices.id"], name=op.f("fk_restriction_state_changes_device_id_devices")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restriction_state_changes")),
    )
    with op.batch_alter_table("restriction_state_changes", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_restriction_state_changes_at"), ["at"], unique=False)
        batch_op.create_index(batch_op.f("ix_restriction_state_changes_device_id"), ["device_id"], unique=False)

    op.create_table(
        "restriction_states",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("setting", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("required", sa.String(length=64), nullable=True),
        sa.Column("actual", sa.String(length=64), nullable=True),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("detail", sa.String(length=255), nullable=True),
        sa.Column("checked_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("changed_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_restriction_states_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restriction_states")),
        sa.UniqueConstraint("device_id", "setting", name="uq_restriction_states_setting"),
    )
    with op.batch_alter_table("restriction_states", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_restriction_states_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_restriction_states_state"), ["state"], unique=False)

    op.create_table(
        "restriction_unlocks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("setting", sa.String(length=32), nullable=False),
        sa.Column("starts_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("until", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("ended_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("ended_by", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_restriction_unlocks_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restriction_unlocks")),
    )
    with op.batch_alter_table("restriction_unlocks", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_restriction_unlocks_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_restriction_unlocks_until"), ["until"], unique=False)

    _upgrade_usb_requests()


def _upgrade_usb_requests() -> None:
    """The tray's "Ask IT for USB access" (app/restriction_requests.py): the request token per device (hashes only)
    and the requests."""
    op.create_table(
        "restriction_request_tokens",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("prev_hash", sa.String(length=64), nullable=True),
        sa.Column("issued_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["device_id"], ["devices.id"], name=op.f("fk_restriction_request_tokens_device_id_devices")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restriction_request_tokens")),
        sa.UniqueConstraint("device_id", name=op.f("uq_restriction_request_tokens_device_id")),
    )
    op.create_table(
        "restriction_requests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("reason", sa.String(length=200), nullable=False),
        sa.Column("minutes", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("expires_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("decided_by", sa.String(length=64), nullable=True),
        sa.Column("decided_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column("unlock_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_restriction_requests_device_id_devices")),
        sa.ForeignKeyConstraint(
            ["unlock_id"],
            ["restriction_unlocks.id"],
            name=op.f("fk_restriction_requests_unlock_id_restriction_unlocks"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restriction_requests")),
    )
    with op.batch_alter_table("restriction_requests", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_restriction_requests_created_at"), ["created_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_restriction_requests_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_restriction_requests_state"), ["state"], unique=False)


def _downgrade_usb_requests() -> None:
    with op.batch_alter_table("restriction_requests", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_restriction_requests_state"))
        batch_op.drop_index(batch_op.f("ix_restriction_requests_device_id"))
        batch_op.drop_index(batch_op.f("ix_restriction_requests_created_at"))
    op.drop_table("restriction_requests")  # before restriction_unlocks (it points at an unlock)
    op.drop_table("restriction_request_tokens")


def downgrade() -> None:
    users = sa.table("users", sa.column("id", sa.Integer()), sa.column("permissions", sa.JSON()))
    bind = op.get_bind()
    for user_id, raw in bind.execute(sa.select(users.c.id, users.c.permissions)).all():
        old = sorted(set(_as_list(raw)))
        new = sorted(set(old) - RIGHTS)
        if new != old:
            bind.execute(users.update().where(users.c.id == user_id).values(permissions=new))

    _downgrade_usb_requests()
    with op.batch_alter_table("restriction_unlocks", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_restriction_unlocks_until"))
        batch_op.drop_index(batch_op.f("ix_restriction_unlocks_device_id"))
    op.drop_table("restriction_unlocks")
    with op.batch_alter_table("restriction_states", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_restriction_states_state"))
        batch_op.drop_index(batch_op.f("ix_restriction_states_device_id"))
    op.drop_table("restriction_states")
    with op.batch_alter_table("restriction_state_changes", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_restriction_state_changes_device_id"))
        batch_op.drop_index(batch_op.f("ix_restriction_state_changes_at"))
    op.drop_table("restriction_state_changes")
    with op.batch_alter_table("restriction_exceptions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_restriction_exceptions_device_id"))
    op.drop_table("restriction_exceptions")
    op.drop_table("restriction_device_status")
    with op.batch_alter_table("restriction_blocked", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_restriction_blocked_device_id"))
        batch_op.drop_index(batch_op.f("ix_restriction_blocked_at"))
    op.drop_table("restriction_blocked")
    with op.batch_alter_table("restriction_assignments", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_restriction_assignments_profile_id"))
    op.drop_table("restriction_assignments")
    op.drop_table("restriction_profiles")
