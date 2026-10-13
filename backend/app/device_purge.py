"""Delete a retired device and everything tied to it (POST /api/devices/{id}/purge).

Retiring keeps the history; purging removes it for good (test data, a PC that never comes back). The audit log is
never touched: the caller writes one `device.purge` row. The Zabbix host is left alone (the operator removes it
there). Every column that points at a device is found from the table metadata, so a table added later is covered:

- a column named `device_id` (and rdp_sessions.server_id): the rows are deleted;
- any other column pointing at a device (rdp_sessions.client_device_id, lines.check_device_id): set to NULL;
- soft references without a foreign key (events.device_id): the rows are deleted;
- control jobs left with no targets are deleted; screenshots of a job that stays lose the link first;
- the MeshCentral node row of the device (when no other device uses that node);
- the device's id is dropped from power schedules and agent rollouts that list devices;
- the access history (device_access_history, app/access_history.py) is never deleted: its rows keep the hostname and
  device_key and lose only the device id (KEEP_ROWS_TABLES).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from .db import Base
from .models import (
    AgentRollout,
    ControlJob,
    ControlJobTarget,
    Device,
    MeshNode,
    PowerSchedule,
    Screenshot,
)

SKIP_TABLES = {"devices", "audit_log"}
EXTRA_DELETE_COLUMNS = {("rdp_sessions", "server_id")}
# Tables whose rows outlive the device: their device column is set to NULL, never deleted.
KEEP_ROWS_TABLES = {"device_access_history"}


def _is_device_column(col: Any) -> bool:
    return any(fk.column.table.name == "devices" for fk in col.foreign_keys) or (
        col.name == "device_id" or col.name.endswith("_device_id")
    )


def _plan() -> tuple[list[tuple[Any, Any]], list[tuple[Any, Any]]]:
    deletes: list[tuple[Any, Any]] = []
    nulls: list[tuple[Any, Any]] = []
    for table in Base.metadata.sorted_tables:
        if table.name in SKIP_TABLES:
            continue
        for col in table.columns:
            if not _is_device_column(col):
                continue
            if table.name in KEEP_ROWS_TABLES:
                nulls.append((table, col))
            elif col.name == "device_id" or (table.name, col.name) in EXTRA_DELETE_COLUMNS:
                deletes.append((table, col))
            else:
                nulls.append((table, col))
    return deletes, nulls


def purge_device(db: Session, device: Device) -> dict[str, int]:
    """Delete `device` and its related rows in the caller's transaction (no commit). Returns counts per table."""
    did = device.id
    counts: dict[str, int] = {}
    deletes, nulls = _plan()

    # Jobs that will have no target left once this device's targets go.
    job_ids = list(db.scalars(select(ControlJobTarget.job_id).where(ControlJobTarget.device_id == did)).all())
    emptied: list[int] = []
    for jid in set(job_ids):
        others = db.scalar(
            select(func.count())
            .select_from(ControlJobTarget)
            .where(ControlJobTarget.job_id == jid, ControlJobTarget.device_id != did)
        )
        if not others:
            emptied.append(jid)

    for table, col in nulls:
        res = db.execute(update(table).where(col == did).values({col.name: None}))
        if res.rowcount:
            counts[f"{table.name}.{col.name} (cleared)"] = res.rowcount

    # A job that is going away must not be pointed at by a screenshot of another device.
    if emptied:
        db.execute(update(Screenshot).where(Screenshot.job_id.in_(emptied)).values(job_id=None))

    for table, col in deletes:
        res = db.execute(delete(table).where(col == did))
        if res.rowcount:
            counts[table.name] = counts.get(table.name, 0) + res.rowcount

    if emptied:
        res = db.execute(delete(ControlJob).where(ControlJob.id.in_(emptied)))
        if res.rowcount:
            counts["control_jobs"] = res.rowcount

    node = device.mesh_node_id
    if node:
        shared = db.scalar(
            select(func.count()).select_from(Device).where(Device.mesh_node_id == node, Device.id != did)
        )
        if not shared:
            res = db.execute(delete(MeshNode).where(MeshNode.node_id == node))
            if res.rowcount:
                counts["mesh_nodes"] = res.rowcount

    for s in db.scalars(select(PowerSchedule)).all():
        ids = [x for x in (s.target_ids or []) if x != did] if s.target == "devices" else list(s.target_ids or [])
        ex = [x for x in (s.exclude_device_ids or []) if x != did]
        if ids != list(s.target_ids or []) or ex != list(s.exclude_device_ids or []):
            s.target_ids, s.exclude_device_ids = ids, ex
            counts["power_schedules (cleaned)"] = counts.get("power_schedules (cleaned)", 0) + 1
    for r in db.scalars(select(AgentRollout).where(AgentRollout.target == "devices")).all():
        ids = [x for x in (r.target_ids or []) if x != did]
        if ids != list(r.target_ids or []):
            r.target_ids = ids
            counts["agent_rollouts (cleaned)"] = counts.get("agent_rollouts (cleaned)", 0) + 1

    db.flush()
    db.expire(device)
    db.execute(delete(Device).where(Device.id == did))
    counts["devices"] = 1
    return counts
