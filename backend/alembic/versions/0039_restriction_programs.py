"""Restrictions: program lists and the PC's own hotspot (request 143)

Revision ID: 0039
Revises: 0038
Create Date: 2026-10-22 18:00:00

- restriction_exceptions.programs (JSON, nullable): an exception of Remote tools / Cloud drives may carry its own
  program lists ({"items": [...], "custom": [{name, exe}]}); NULL = every built-in program, none of its own (as before).
- The PC's own hotspot is a setting of its own now ("hotspot"; tethering = a phone's internet over USB only). Until now
  "tethering" covered both, so no PC may get weaker: every profile without a hotspot entry gets tethering's mode and
  value, and every tethering exception gets a hotspot exception with the same mode, value, note and end time (unless
  the device already has one). The code also reads a missing hotspot as tethering's (restrictions.profile_entry).
Downgrade takes the hotspot entries and exceptions out again (an older server refuses an unknown setting) and drops the
column.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_profiles = sa.table("restriction_profiles", sa.column("id", sa.Integer), sa.column("settings", sa.JSON))
_exceptions = sa.table(
    "restriction_exceptions",
    sa.column("id", sa.Integer),
    sa.column("device_id", sa.Integer),
    sa.column("setting", sa.String),
    sa.column("mode", sa.String),
    sa.column("value", sa.String),
    sa.column("ssids", sa.JSON),
    sa.column("sites", sa.JSON),
    sa.column("note", sa.String),
    sa.column("until", app.timeutil.UTCDateTime),
    sa.column("created_by", sa.String),
    sa.column("created_at", app.timeutil.UTCDateTime),
    sa.column("updated_at", app.timeutil.UTCDateTime),
)


def _as_dict(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


def upgrade() -> None:
    with op.batch_alter_table("restriction_exceptions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("programs", sa.JSON(), nullable=True))
    conn = op.get_bind()
    for pid, raw in conn.execute(sa.select(_profiles.c.id, _profiles.c.settings)).all():
        settings = _as_dict(raw)
        if settings is None or "hotspot" in settings or not isinstance(settings.get("tethering"), dict):
            continue
        t = settings["tethering"]
        conn.execute(
            _profiles.update()
            .where(_profiles.c.id == pid)
            .values(settings={**settings, "hotspot": {"mode": t.get("mode"), "value": t.get("value")}})
        )
    rows = conn.execute(sa.select(_exceptions).where(_exceptions.c.setting.in_(("tethering", "hotspot")))).all()
    has_hotspot = {r.device_id for r in rows if r.setting == "hotspot"}
    for r in rows:
        if r.setting != "tethering" or r.device_id in has_hotspot:
            continue
        conn.execute(
            _exceptions.insert().values(
                device_id=r.device_id,
                setting="hotspot",
                mode=r.mode,
                value=r.value,
                ssids=[],
                sites=[],
                note=r.note,
                until=r.until,
                created_by=r.created_by,
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
        )


def downgrade() -> None:
    conn = op.get_bind()
    for pid, raw in conn.execute(sa.select(_profiles.c.id, _profiles.c.settings)).all():
        settings = _as_dict(raw)
        if settings is None or "hotspot" not in settings:
            continue
        conn.execute(
            _profiles.update()
            .where(_profiles.c.id == pid)
            .values(settings={k: v for k, v in settings.items() if k != "hotspot"})
        )
    conn.execute(_exceptions.delete().where(_exceptions.c.setting == "hotspot"))
    with op.batch_alter_table("restriction_exceptions", schema=None) as batch_op:
        batch_op.drop_column("programs")
