"""phase 2 control rights, and identity claims of devices

Revision ID: 0013
Revises: 0012
Create Date: 2026-09-28 20:00:00

- users.permissions: the right "remote.connect" is renamed "remote.control" (full remote control). New rights
  (remote.view, scripts.run, software.install) need no data change. Downgrade maps the name back and drops
  the rights the older catalog doesn't know.
- device_identity_claims: another agent that claims to be a device (a second Zabbix host with the same
  device_key, or a different MeshCentral node id). The sync keeps its facts here instead of applying them;
  an admin decides (security review D1).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_ONLY = {"remote.view", "scripts.run", "software.install"}


def _as_list(value: Any) -> list[str]:
    if isinstance(value, str):  # a driver that hands JSON back as text
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return [str(v) for v in value] if isinstance(value, list) else []


def _rewrite_permissions(rename: dict[str, str], drop: set[str]) -> None:
    users = sa.table("users", sa.column("id", sa.Integer()), sa.column("permissions", sa.JSON()))
    bind = op.get_bind()
    for user_id, raw in bind.execute(sa.select(users.c.id, users.c.permissions)).all():
        old = _as_list(raw)
        new = sorted({rename.get(p, p) for p in old} - drop)
        if new != sorted(set(old)):
            bind.execute(users.update().where(users.c.id == user_id).values(permissions=new))


def upgrade() -> None:
    _rewrite_permissions({"remote.connect": "remote.control"}, set())

    op.create_table(
        "device_identity_claims",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("claim_key", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("zabbix_host_id", sa.String(length=32), nullable=True),
        sa.Column("host_name", sa.String(length=128), nullable=True),
        sa.Column("bound_host_id", sa.String(length=32), nullable=True),
        sa.Column("bound_host_name", sa.String(length=128), nullable=True),
        sa.Column("ips", sa.JSON(), nullable=False),
        sa.Column("agent_version", sa.String(length=32), nullable=True),
        sa.Column("mesh_node_id", sa.String(length=128), nullable=True),
        sa.Column("first_seen_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("last_seen_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("resolved_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("resolved_by", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_device_identity_claims_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_identity_claims")),
        sa.UniqueConstraint("device_id", "kind", "claim_key", name="uq_device_identity_claims_claim"),
    )
    with op.batch_alter_table("device_identity_claims", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_device_identity_claims_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_device_identity_claims_status"), ["status"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("device_identity_claims", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_device_identity_claims_status"))
        batch_op.drop_index(batch_op.f("ix_device_identity_claims_device_id"))
    op.drop_table("device_identity_claims")

    _rewrite_permissions({"remote.control": "remote.connect"}, NEW_ONLY)
