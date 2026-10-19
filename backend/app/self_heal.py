"""Self-healing (request 123): the update check tells a PC to restart a stuck Orbit service by itself.

Found on WIN-OBU4J742GQC (15 Oct): the MeshCentral agent ("Orbit Remote", service key "Mesh Agent") stayed "Running"
but stopped talking to MeshCentral for hours, while the PC was on and its updater reached Orbit. Before, only an admin
could fix it (stop WmiPrvSE, restart Mesh Agent).

- The PC Helper's updater declares caps "self_heal" at its authenticated check-in (PC Helper 0.7+).
- The answer then carries heal = ["remote"] when the PC's MeshCentral node has not been connected for REMOTE_DOWN_FOR
  while its updater is checking in (so the PC is on), MeshCentral's list is current, and the node was connected at
  least once (a PC whose remote control never worked needs "Repair remote control", app/mesh_repair.py, instead).
- At most once per HEAL_EVERY per PC (AppSetting HEALED; the PC keeps its own once-an-hour limit too). Restarting the
  remote-control agent doesn't touch the person at the PC, so trading PCs get it in market hours as well.
- Orbit Monitor (Zabbix) is already covered by zabbix_stale; a hung WMI provider is found and stopped by the PC itself
  (its WMI calls time out, PC Helper 0.7+).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from .models import AppSetting, Device
from .timeutil import as_utc, iso, parse_ts, utcnow

HEAL_CAP = "self_heal"
REMOTE = "remote"
REMOTE_DOWN_FOR = timedelta(minutes=15)
HEAL_EVERY = timedelta(hours=1)
HEALED = "self_heal.offered"  # AppSetting row: {device id: when the last heal was offered}


def remote_down_since(db: Session, device: Device, now: datetime) -> datetime | None:
    """When the device's MeshCentral agent was last connected, if it has not been for REMOTE_DOWN_FOR; else None."""
    from .remote_link import MeshView

    if not device.mesh_node_id:
        return None
    view = MeshView.load(db, now)
    if not view.fresh or not view.listed(device.mesh_node_id) or view.online(device.mesh_node_id):
        return None
    node = view.nodes.get(device.mesh_node_id)
    last = node.last_connect_at if node is not None else None
    if last is None or now - as_utc(last) < REMOTE_DOWN_FOR:
        return None
    return as_utc(last)


def heal_for(db: Session, device: Device, caps: set[str], now: datetime | None = None) -> dict[str, Any] | None:
    """The check-in's heal order, or None. Remembers the offer (at most one per HEAL_EVERY). The caller commits."""
    if HEAL_CAP not in caps or device.state == "retired":
        return None
    now = now or utcnow()
    since = remote_down_since(db, device, now)
    if since is None:
        return None
    row = db.get(AppSetting, HEALED)
    offered = dict(row.value) if row is not None and isinstance(row.value, dict) else {}
    last = parse_ts(str(offered.get(str(device.id)) or ""))
    if last is not None and now - as_utc(last) < HEAL_EVERY:
        return None
    offered[str(device.id)] = iso(now)
    if row is None:
        row = AppSetting(key=HEALED)
        db.add(row)
    row.value = offered
    row.updated_by = "orbit-agent"
    row.updated_at = now
    from .models import Event

    db.add(
        Event(
            severity="info",
            kind="self_heal",
            title=f"{device.hostname}: remote control not connected since {iso(since)}, PC Helper told to restart it"[
                :255
            ],
            device_id=device.id,
            room_id=device.room_id,
        )
    )
    return {"parts": [REMOTE], "reason": "remote_down", "since": iso(since)}
