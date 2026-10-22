"""Old MeshCentral nodes (request 142): when a PC got a new MeshCentral agent (a repair, a reinstall, a copied PC's new
identity), its old node stays in MeshCentral's device list for ever, offline, and confuses whoever opens MeshCentral.
Orbit removes such a node from MeshCentral, with care:

- the node was replaced: an audit row device.mesh_relink (the automatic re-link, app/device_identity.py) or
  device.identity_accept_mesh / device.identity_move (an admin accepted the new link) moved the device from it to
  another node more than REPLACED_FOR ago;
- MeshCentral still lists it, in Orbit's own device group (mesh_nodes holds only those), offline, and its last
  connection is older than the re-link (it never came back);
- it is NOT linked to any device (retired ones included), and the device it belonged to now uses another node that
  MeshCentral lists;
- dry run first: the first pass that finds a node only plans it (audit mesh.old_node_planned, kept in PLANNED_SETTING);
  it is removed DRY_RUN_FOR later, if it still matches every rule then (audit mesh.old_node_removed, or
  mesh.old_node_remove_failed with MeshCentral's answer). At most MAX_PER_PASS removals per pass, one pass an hour.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .mesh import MeshError
from .models import AppSetting, AuditLog, Device, MeshNode
from .timeutil import as_utc, iso, parse_ts, utcnow

log = logging.getLogger("orbit.mesh_cleanup")

REPLACED_FOR = timedelta(days=7)
DRY_RUN_FOR = timedelta(hours=24)
EVERY = timedelta(hours=1)
MAX_PER_PASS = 20
PLANNED_SETTING = "mesh.old_nodes_planned"  # {node id: {"at": iso, "device_id": id, "hostname": str}}
LAST_SETTING = "mesh.old_nodes_last_pass"
CLEANUP_USER = "Orbit (clean-up)"
RELINK_ACTIONS = ("device.mesh_relink", "device.identity_accept_mesh", "device.identity_move")


def _setting(db: Session, key: str) -> tuple[AppSetting | None, Any]:
    row = db.get(AppSetting, key)
    return row, row.value if row is not None else None


def _put(db: Session, row: AppSetting | None, key: str, value: Any, now: datetime) -> None:
    if row is None:
        row = AppSetting(key=key)
        db.add(row)
    row.value = value
    row.updated_by = "mesh-cleanup"
    row.updated_at = now


def candidates(db: Session, now: datetime) -> dict[str, dict[str, Any]]:
    """{old node id: {device_id, hostname, replaced_at}} for every node that may be removed now (module docstring)."""
    from .remote_link import MeshView

    view = MeshView.load(db, now)
    if not view.fresh:
        return {}
    linked = {n for n in db.scalars(select(Device.mesh_node_id).where(Device.mesh_node_id.is_not(None)))}
    out: dict[str, dict[str, Any]] = {}
    rows = db.scalars(
        select(AuditLog).where(AuditLog.action.in_(RELINK_ACTIONS), AuditLog.at <= now - REPLACED_FOR)
    ).all()
    for a in rows:
        detail = a.detail if isinstance(a.detail, dict) else {}
        old = str(detail.get("from_mesh_node_id") or "")
        if not old or old in linked or old in out:
            continue
        node = view.nodes.get(old)
        if node is None or not view.listed(old) or node.online:
            continue
        when = as_utc(a.at)
        if node.last_connect_at is not None and as_utc(node.last_connect_at) > when:
            continue  # it connected again after the re-link: leave it for a person
        d = db.get(Device, a.target_id) if a.target_id is not None else None
        if d is None or not d.mesh_node_id or d.mesh_node_id == old or not view.listed(d.mesh_node_id):
            continue
        out[old] = {"device_id": d.id, "hostname": d.hostname, "replaced_at": iso(when)}
    return out


def _audit(db: Session, action: str, node_id: str, info: dict[str, Any], extra: dict[str, Any] | None = None) -> None:
    db.add(
        AuditLog(
            user_id=None,
            username=CLEANUP_USER,
            action=action,
            target_type="device",
            target_id=info.get("device_id"),
            detail={"mesh_node_id": node_id, "hostname": info.get("hostname"), **(extra or {})},
            ip="",
        )
    )


def run_once(db: Session, mesh: Any, now: datetime | None = None, force: bool = False) -> tuple[int, int]:
    """One pass (at most once per EVERY unless force): (planned, removed). Never raises for one node."""
    now = now or utcnow()
    last_row, last = _setting(db, LAST_SETTING)
    t = parse_ts(str(last or ""))
    if not force and t is not None and now - as_utc(t) < EVERY:
        return 0, 0
    _put(db, last_row, LAST_SETTING, iso(now), now)
    found = candidates(db, now)
    plan_row, raw = _setting(db, PLANNED_SETTING)
    planned: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
    new_plan: dict[str, Any] = {}
    n_planned = n_removed = 0
    for node_id, info in found.items():
        seen = planned.get(node_id) if isinstance(planned.get(node_id), dict) else None
        at = parse_ts(str((seen or {}).get("at") or ""))
        if at is None:
            new_plan[node_id] = {"at": iso(now), **info}
            _audit(db, "mesh.old_node_planned", node_id, info, {"remove_after": iso(now + DRY_RUN_FOR)})
            n_planned += 1
            continue
        if now - as_utc(at) < DRY_RUN_FOR or n_removed >= MAX_PER_PASS:
            new_plan[node_id] = seen
            continue
        try:
            mesh.remove_node(node_id)
        except (MeshError, TimeoutError, OSError) as exc:  # one node's trouble never stops the others
            new_plan[node_id] = seen
            _audit(db, "mesh.old_node_remove_failed", node_id, info, {"error": str(exc)[:200]})
            log.warning("old MeshCentral node %s not removed: %s", node_id, exc)
            continue
        row = db.scalar(select(MeshNode).where(MeshNode.node_id == node_id))
        if row is not None:
            db.delete(row)
        _audit(db, "mesh.old_node_removed", node_id, info, {"replaced_at": info.get("replaced_at")})
        n_removed += 1
        log.info("removed old MeshCentral node %s of %s", node_id, info.get("hostname"))
    _put(db, plan_row, PLANNED_SETTING, new_plan, now)  # a node that no longer matches is dropped from the plan
    db.commit()
    return n_planned, n_removed
