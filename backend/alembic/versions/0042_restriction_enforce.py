"""Report only by default: enforce per PC (user, 23 Oct 2026)

Revision ID: 0042
Revises: 0041
Create Date: 2026-10-23 16:00:00

- restriction_enforce: the PCs switched to "Enforce the blocks on this PC". A profile's Enforce settings take effect
  only on these PCs; every other PC gets them as Report only (app/restrictions.py PolicyContext.effective).
- Today's data: profiles keep their settings. The only PCs switched on are those with their own (device-level)
  assignment to a profile that has an Enforce setting (the lab PC ORBIT-LAB-05 keeps its enforce test). Every PC that
  got its blocks through the default, a branch, a room or the RDP-server profile reports only from now on.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REASON = "Kept on: the PC had its own profile with Enforce settings (report-only change, 23 Oct 2026)"


def _has_enforce(raw: object) -> bool:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return False
    if not isinstance(raw, dict):
        return False
    return any(isinstance(v, dict) and v.get("mode") == "enforce" for v in raw.values())


def upgrade() -> None:
    op.create_table(
        "restriction_enforce",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("until", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("set_by", sa.String(length=64), nullable=False),
        sa.Column("set_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["device_id"], ["devices.id"], name=op.f("fk_restriction_enforce_device_id_devices"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restriction_enforce")),
        sa.UniqueConstraint("device_id", name=op.f("uq_restriction_enforce_device_id")),
    )
    bind = op.get_bind()
    enforcing = {
        int(pid)
        for pid, settings in bind.execute(sa.text("SELECT id, settings FROM restriction_profiles"))
        if _has_enforce(settings)
    }
    rows = bind.execute(
        sa.text(
            "SELECT a.target_id FROM restriction_assignments a JOIN devices d ON d.id = a.target_id "
            "WHERE a.target = 'device' AND a.profile_id IN :ids"
        ).bindparams(sa.bindparam("ids", expanding=True)),
        {"ids": sorted(enforcing) or [-1]},
    ).all()
    table = sa.table(
        "restriction_enforce",
        sa.column("device_id", sa.Integer()),
        sa.column("reason", sa.String()),
        sa.column("until", app.timeutil.UTCDateTime()),
        sa.column("set_by", sa.String()),
        sa.column("set_at", app.timeutil.UTCDateTime()),
    )
    now = datetime.now(UTC).replace(microsecond=0)
    if rows:
        op.bulk_insert(
            table,
            [
                {"device_id": int(r[0]), "reason": REASON, "until": None, "set_by": "orbit", "set_at": now}
                for r in sorted(set(rows))
            ],
        )


def downgrade() -> None:
    op.drop_table("restriction_enforce")
