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
- Request 142: when AUTO_REPAIR_AFTER heals were offered and the node still has not reconnected, Orbit also asks for
  "Repair remote control" by itself (auto_repair: once a day per PC, never over an open request, trading PCs get it
  after the market close, audited).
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
# Request 142: two heals offered without a reconnect in between: "Repair remote control" by itself, once a day.
HISTORY = "self_heal.history"  # AppSetting row: {device id: [iso times of the heals offered]}
AUTO_REPAIRED = "self_heal.auto_repair"  # AppSetting row: {device id: when Orbit last asked for a repair itself}
AUTO_REPAIR_AFTER = 2
AUTO_REPAIR_EVERY = timedelta(hours=24)
AUTOFIX_USER = "Orbit (autofix)"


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


def _setting(db: Session, key: str) -> tuple[AppSetting | None, dict[str, Any]]:
    row = db.get(AppSetting, key)
    return row, dict(row.value) if row is not None and isinstance(row.value, dict) else {}


def _put(db: Session, row: AppSetting | None, key: str, value: dict[str, Any], now: datetime) -> None:
    if row is None:
        row = AppSetting(key=key)
        db.add(row)
    row.value = value
    row.updated_by = "orbit-agent"
    row.updated_at = now


def auto_repair(db: Session, device: Device, caps: set[str], settings: Any, now: datetime) -> bool:
    """Request 142: remote control stayed down after AUTO_REPAIR_AFTER self-heals with no reconnect in between, so
    Orbit asks for "Repair remote control" by itself (app/mesh_repair.py: the PC reinstalls its MeshCentral agent at
    its next check-in; a Trading PC only after the market close). At most once per AUTO_REPAIR_EVERY per PC, never
    over an open request. Audited (user "Orbit (autofix)") with an event. True = asked."""
    from . import mesh_repair
    from .agent_updates import agent_version_of, reported_versions
    from .models import AuditLog, Event
    from .remote_link import REPAIR_CAP

    if settings is None or REPAIR_CAP not in caps or device.state != "approved":
        return False
    if mesh_repair.open_request(db, device.id, now) is not None:
        return False
    row, asked = _setting(db, AUTO_REPAIRED)
    last = parse_ts(str(asked.get(str(device.id)) or ""))
    if last is not None and now - as_utc(last) < AUTO_REPAIR_EVERY:
        return False
    current = agent_version_of(device, reported_versions(db, [device.id]).get(device.id))
    installer = mesh_repair.pick_installer(db, settings, current)
    if installer is None:
        return False
    mesh_repair.request(db, device, AUTOFIX_USER, installer)
    asked = {k: v for k, v in asked.items() if (t := parse_ts(str(v))) and now - as_utc(t) < AUTO_REPAIR_EVERY}
    asked[str(device.id)] = iso(now)
    _put(db, row, AUTO_REPAIRED, asked, now)
    db.add(
        AuditLog(
            user_id=None,
            username=AUTOFIX_USER,
            action="remote_link.repair",
            target_type="device",
            target_id=device.id,
            detail={
                "hostname": device.hostname,
                "result": "ok",
                "why": f"remote control still not connected after {AUTO_REPAIR_AFTER} restarts by PC Helper",
                "installer_version": installer.version,
            },
            ip="",
        )
    )
    db.add(
        Event(
            severity="warning",
            kind="self_heal",
            title=(
                f"{device.hostname}: remote control did not come back after {AUTO_REPAIR_AFTER} restarts, Orbit asked "
                "for Repair remote control by itself"
            )[:255],
            device_id=device.id,
            room_id=device.room_id,
        )
    )
    return True


def heal_for(
    db: Session, device: Device, caps: set[str], now: datetime | None = None, settings: Any = None
) -> dict[str, Any] | None:
    """The check-in's heal order, or None. Remembers the offer (at most one per HEAL_EVERY). After AUTO_REPAIR_AFTER
    offers without a reconnect, also asks for "Repair remote control" (auto_repair). The caller commits."""
    if HEAL_CAP not in caps or device.state == "retired":
        return None
    now = now or utcnow()
    since = remote_down_since(db, device, now)
    if since is None:
        return None
    row, offered = _setting(db, HEALED)
    last = parse_ts(str(offered.get(str(device.id)) or ""))
    if last is not None and now - as_utc(last) < HEAL_EVERY:
        return None
    offered[str(device.id)] = iso(now)
    _put(db, row, HEALED, offered, now)
    # The offers since the node last connected (an offer before a reconnect doesn't count).
    hrow, history = _setting(db, HISTORY)
    mine = [t for t in history.get(str(device.id)) or [] if (p := parse_ts(str(t))) and as_utc(p) >= since]
    if len(mine) >= AUTO_REPAIR_AFTER:
        auto_repair(db, device, caps, settings, now)
    history[str(device.id)] = [*mine, iso(now)][-AUTO_REPAIR_AFTER - 2 :]
    _put(db, hrow, HISTORY, history, now)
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
