"""Lifetime access history: device_access_history

Revision ID: 0027
Revises: 0026
Create Date: 2026-10-13 12:00:00

- device_access_history: every request to join Orbit and every admin decision on it, per device (app/access_history.py).
  Append-only and never deleted (not by the nightly clean-up, not by "Delete for good", no delete API), so device_id
  has no foreign key: a purge clears it and keeps the row.
- Backfill from what exists, every row marked backfilled (the device page says "from older records"):
  - Orbit Setup requests: the audit log's setup.enroll rows (the code's name, the address, the room asked for; the
    first one of a PC is "requested", later ones "rejoined"), else each enrollment's first request (and a later
    "rejoined" when Setup ran again);
  - "requested" when Orbit first saw an agent device that has no Orbit Setup request (devices.created_at);
  - the audit log's approvals (one or several), retires, ignores ("rejected"), restores, purges and devices added by
    hand, with the user who did it;
  - "approved" at devices.approved_at for an approval the audit log no longer has (or never had: the RDP placement
    rule).
Downgrade drops the table: its rows are lost, the older records it was made from stay.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UTC_DT = app.timeutil.UTCDateTime

AUDIT_ACTIONS = (
    "setup.enroll",
    "device.approve",
    "device.approve_bulk",
    "device.retire",
    "device.ignore",
    "device.restore",
    "device.purge",
    "device.create",
)
# Orbit Setup ran again on the PC: its enrollment was updated this long after it was made.
RERUN_AFTER = timedelta(minutes=1)
# An approval the audit log has covers devices.approved_at within this much.
SAME_APPROVAL = timedelta(minutes=5)


def upgrade() -> None:
    table = op.create_table(
        "device_access_history",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("at", UTC_DT(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=True),
        sa.Column("device_key", sa.String(length=128), nullable=False),
        sa.Column("hostname", sa.String(length=128), nullable=False),
        sa.Column("event", sa.String(length=16), nullable=False),
        sa.Column("install_code_id", sa.Integer(), nullable=True),
        sa.Column("install_code_label", sa.String(length=120), nullable=True),
        sa.Column("agent_version", sa.String(length=32), nullable=True),
        sa.Column("setup_version", sa.String(length=32), nullable=True),
        sa.Column("source_ip", sa.String(length=64), nullable=True),
        sa.Column("actor", sa.String(length=120), nullable=True),
        sa.Column("note", sa.String(length=255), nullable=True),
        sa.Column("backfilled", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_access_history")),
    )
    with op.batch_alter_table("device_access_history", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_device_access_history_at"), ["at"], unique=False)
        batch_op.create_index(batch_op.f("ix_device_access_history_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_device_access_history_device_key"), ["device_key"], unique=False)
        batch_op.create_index(batch_op.f("ix_device_access_history_event"), ["event"], unique=False)
    rows = _backfill(op.get_bind())
    if rows:
        op.bulk_insert(table, rows)


def downgrade() -> None:
    with op.batch_alter_table("device_access_history", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_device_access_history_event"))
        batch_op.drop_index(batch_op.f("ix_device_access_history_device_key"))
        batch_op.drop_index(batch_op.f("ix_device_access_history_device_id"))
        batch_op.drop_index(batch_op.f("ix_device_access_history_at"))
    op.drop_table("device_access_history")


# ---- backfill -------------------------------------------------------------------------------------------------------
# Lightweight table definitions (never the app's models, which change after this migration).

_branches = sa.table("branches", sa.column("id", sa.Integer), sa.column("name", sa.String))
_rooms = sa.table(
    "rooms", sa.column("id", sa.Integer), sa.column("name", sa.String), sa.column("branch_id", sa.Integer)
)
_codes = sa.table("install_codes", sa.column("id", sa.Integer), sa.column("label", sa.String))
_devices = sa.table(
    "devices",
    sa.column("id", sa.Integer),
    sa.column("device_key", sa.String),
    sa.column("hostname", sa.String),
    sa.column("discovered_by", sa.String),
    sa.column("created_at", UTC_DT()),
    sa.column("approved_at", UTC_DT()),
)
_enrollments = sa.table(
    "enrollments",
    sa.column("id", sa.Integer),
    sa.column("device_key", sa.String),
    sa.column("device_id", sa.Integer),
    sa.column("install_code_id", sa.Integer),
    sa.column("hostname", sa.String),
    sa.column("room_id", sa.Integer),
    sa.column("source", sa.String),
    sa.column("consent_at", UTC_DT()),
    sa.column("created_at", UTC_DT()),
    sa.column("updated_at", UTC_DT()),
)
_audit = sa.table(
    "audit_log",
    sa.column("id", sa.Integer),
    sa.column("at", UTC_DT()),
    sa.column("username", sa.String),
    sa.column("action", sa.String),
    sa.column("target_type", sa.String),
    sa.column("target_id", sa.Integer),
    sa.column("detail", sa.JSON),
    sa.column("ip", sa.String),
)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _detail(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
        except ValueError:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def _text(value: Any, length: int) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text[:length] or None


def _backfill(conn: sa.engine.Connection) -> list[dict[str, Any]]:
    branches = {r.id: r.name for r in conn.execute(sa.select(_branches.c.id, _branches.c.name))}
    rooms = {
        r.id: f"{branches.get(r.branch_id, '?')} → {r.name}"
        for r in conn.execute(sa.select(_rooms.c.id, _rooms.c.name, _rooms.c.branch_id))
    }
    codes = {
        r.id: (r.label or "").strip() or "Unnamed code" for r in conn.execute(sa.select(_codes.c.id, _codes.c.label))
    }
    devices = {r.id: r for r in conn.execute(sa.select(_devices))}
    by_key = {r.device_key: r for r in devices.values()}
    enrollments = list(conn.execute(sa.select(_enrollments).order_by(_enrollments.c.created_at, _enrollments.c.id)))
    audit = list(
        conn.execute(sa.select(_audit).where(_audit.c.action.in_(AUDIT_ACTIONS)).order_by(_audit.c.at, _audit.c.id))
    )
    out: list[dict[str, Any]] = []

    def add(event: str, at: datetime | None, dev: Any = None, **kw: Any) -> None:
        when = _aware(at)
        if when is None:
            return
        row = {
            "at": when,
            "device_id": dev.id if dev is not None else None,
            "device_key": (dev.device_key if dev is not None else "") or "",
            "hostname": (dev.hostname if dev is not None else "") or "",
            "event": event,
            "install_code_id": None,
            "install_code_label": None,
            "agent_version": None,
            "setup_version": None,
            "source_ip": None,
            "actor": None,
            "note": None,
            "backfilled": True,
        }
        for k, v in kw.items():
            if v is not None and v != "":
                row[k] = v
        row["device_key"] = str(row["device_key"])[:128]
        row["hostname"] = str(row["hostname"])[:128]
        out.append(row)

    # Orbit Setup requests from the audit log (each enroll is one request; the first per PC is "requested").
    asked_keys: set[str] = set()
    for a in audit:
        if a.action != "setup.enroll":
            continue
        d = _detail(a.detail)
        key = _text(d.get("device_key"), 128) or ""
        dev = by_key.get(key) or (devices.get(a.target_id) if a.target_type == "device" else None)
        code_id = d.get("code_id") if isinstance(d.get("code_id"), int) else None
        label = _text(d.get("label"), 120) if code_id is not None else None
        add(
            "rejoined" if key and key in asked_keys else "requested",
            a.at,
            dev,
            device_key=key or None,
            hostname=_text(d.get("hostname"), 128),
            install_code_id=code_id,
            install_code_label=(label or codes.get(code_id) or "Unnamed code") if code_id is not None else None,
            source_ip=_text(a.ip, 64),
            actor="Orbit Setup",
            note=_text(d.get("room"), 255),
        )
        if key:
            asked_keys.add(key)

    # Enrollments the audit log has no request for (pruned, demo data): the first request, and a later Setup run.
    for e in enrollments:
        if e.device_key in asked_keys:
            continue
        from_setup = e.install_code_id is not None or e.consent_at is not None or e.source == "setup"
        if not from_setup:
            continue
        dev = devices.get(e.device_id) or by_key.get(e.device_key)
        code = {"install_code_id": e.install_code_id, "install_code_label": codes.get(e.install_code_id)}
        created, updated = _aware(e.created_at), _aware(e.updated_at)
        rerun = e.source == "setup" and created is not None and updated is not None and updated - created > RERUN_AFTER
        common = {
            "device_key": e.device_key,
            "hostname": e.hostname or None,
            "actor": "Orbit Setup",
            "note": rooms.get(e.room_id) if not rerun else None,
        }
        # The code on the enrollment is the newest run's: it goes on that row only.
        add("requested", created, dev, **common, **({} if rerun else code))
        if rerun:
            add("rejoined", updated, dev, **{**common, "note": rooms.get(e.room_id)}, **code)
        asked_keys.add(e.device_key)

    # Agent devices Orbit saw first, with no Orbit Setup request at all.
    enrolled = {e.device_key for e in enrollments} | {e.device_id for e in enrollments if e.device_id is not None}
    for dev in devices.values():
        if dev.discovered_by != "agent" or dev.device_key in asked_keys:
            continue
        if dev.device_key in enrolled or dev.id in enrolled:
            continue
        add("requested", dev.created_at, dev, actor="Orbit agent")

    # The audit log's admin actions.
    approvals: dict[int, list[datetime]] = {}
    for a in audit:
        d = _detail(a.detail)
        dev = devices.get(a.target_id) if a.target_type == "device" and a.target_id is not None else None
        actor = _text(a.username, 120)
        ip = _text(a.ip, 64)
        if a.action == "device.approve" and dev is not None:
            add("approved", a.at, dev, actor=actor, source_ip=ip, note=rooms.get(d.get("room_id")))
            approvals.setdefault(dev.id, []).append(_aware(a.at))  # type: ignore[arg-type]
        elif a.action == "device.approve_bulk":
            for did in d.get("approved_ids") or []:
                bulk_dev = devices.get(did) if isinstance(did, int) else None
                if bulk_dev is None:
                    continue
                add("approved", a.at, bulk_dev, actor=actor, source_ip=ip)
                approvals.setdefault(bulk_dev.id, []).append(_aware(a.at))  # type: ignore[arg-type]
        elif a.action in ("device.retire", "device.ignore", "device.restore"):
            # A device deleted for good since: its hostname from the entry, without a device id.
            name = _text(d.get("hostname"), 128) if dev is None else None
            if dev is None and name is None:
                continue
            event = {"device.retire": "retired", "device.ignore": "rejected", "device.restore": "restored"}[a.action]
            note = "Ignored (found by the network scan)" if a.action == "device.ignore" else None
            add(event, a.at, dev, hostname=name, actor=actor, source_ip=ip, note=note)
        elif a.action == "device.create" and dev is not None:
            add("added", a.at, dev, actor=actor, source_ip=ip, note=rooms.get(d.get("room_id")))
        elif a.action == "device.purge":
            # The device is gone: its rows keep the hostname, without a device id (like a purge from now on).
            add("purged", a.at, None, hostname=_text(d.get("hostname"), 128), actor=actor, source_ip=ip)

    # Approvals the audit log no longer has (or never had: the RDP placement rule approves by itself).
    for dev in devices.values():
        at = _aware(dev.approved_at)
        if at is None:
            continue
        if any(abs(at - x) <= SAME_APPROVAL or x >= at for x in approvals.get(dev.id, [])):
            continue
        add("approved", at, dev)

    out.sort(key=lambda r: r["at"])
    return out
