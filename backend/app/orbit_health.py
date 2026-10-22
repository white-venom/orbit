"""Orbit health (request 117): is Orbit itself working on each PC? Alerts in the "Orbit health" group and the
Overview card (routers/alerts.py /alerts/health).

- Online, monitoring agent missing: Zabbix says the PC is silent while its MeshCentral agent is connected now
  (DESKTOP-1K5D4EI showed Offline while it was on and Remote worked). mesh_presence() makes such a PC "online" with
  monitoring_missing set, everywhere fleet_live() is used, so it is never counted or shown as Offline.
- PC Helper updater silent: the updater checks in every 15 minutes; online for over an hour without a check-in.
- PC Helper update failed, refused (bad signature or hash) or stuck at "started".
- Online but remote control down: the existing rule pc.remote_link (app/alerts.py), shown in the same group.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import AgentUpdateStatus, AppSetting, Device, Event
from .providers.base import DeviceLive
from .timeutil import as_utc, iso, parse_ts

log = logging.getLogger("orbit.health")

GROUP = "Orbit health"
UPDATER_SILENT_FOR = timedelta(hours=1)  # the updater runs every 15 minutes (and 5 minutes after start-up)
UPDATE_STUCK_FOR = timedelta(hours=1)  # an install that reported "started" and nothing after it
MONITORING_MISSING_FOR = timedelta(minutes=15)  # a Zabbix agent restart or a short blip never raises the alert
MISSING_SINCE = "alerts.monitoring_missing_since"  # AppSetting row: {device id: first seen Zabbix-silent, Mesh-on}
# A PC Helper update stops the monitoring agent, and after it the PC reports under its unique Zabbix name only from its
# updater's next check-in (request 122): no "monitoring missing" alert, and no autofix, while an install runs or within
# this long after its last report (audit 22 Oct 2026, finding 5).
UPDATE_QUIET = timedelta(minutes=30)


def updating_ids(db: Session, ids: list[int], now: datetime) -> set[int]:
    """Devices whose PC Helper install runs now ("started") or reported within UPDATE_QUIET."""
    if not ids:
        return set()
    rows = db.execute(
        select(AgentUpdateStatus.device_id, AgentUpdateStatus.status, AgentUpdateStatus.last_report_at).where(
            AgentUpdateStatus.device_id.in_(ids)
        )
    ).all()
    return {
        dev_id
        for dev_id, status, at in rows
        if status == "started" or (at is not None and now - as_utc(at) < UPDATE_QUIET)
    }


STATE_EVENT_KINDS = ("device_offline", "device_online")  # = live.STATE_EVENT_KINDS (no import: live imports us)


def _mesh_online_ids(db: Session, devices: list[Device], live: dict[int, DeviceLive]) -> dict[int, datetime]:
    """{device id: when MeshCentral last confirmed it} for the devices Zabbix reports offline while their own
    MeshCentral agent is connected now. Only "offline" (Zabbix answered and the agent is silent) counts, never
    "unknown" (Zabbix itself unreachable), and only while MeshCentral's list is current."""
    from .rdp_clients import is_rdp_only
    from .remote_link import MeshView

    cands = [
        d
        for d in devices
        if d.mesh_node_id
        and d.state != "retired"
        and not is_rdp_only(d)
        and live.get(d.id, DeviceLive()).online == "offline"
    ]
    if not cands:
        return {}
    view = MeshView.load(db)
    if not view.fresh or view.last_sync is None:
        return {}
    return {d.id: view.last_sync for d in cands if view.online(d.mesh_node_id)}


def mesh_presence(db: Session, devices: list[Device], live: dict[int, DeviceLive]) -> dict[int, DeviceLive]:
    """Zabbix-silent devices that MeshCentral sees connected: "online", monitoring agent missing. Their Zabbix
    values are old, so none is kept (CPU, users, internet: unknown). Never raises (the live view must not break)."""
    try:
        found = _mesh_online_ids(db, devices, live)
    except Exception:
        log.warning("MeshCentral presence check skipped", exc_info=True)
        return live
    for dev_id, seen in found.items():
        live[dev_id] = DeviceLive(online="online", health="warning", last_seen_at=seen, monitoring_missing=True)
    return live


def _online_since(db: Session, ids: list[int]) -> dict[int, datetime]:
    """When each device came back online, if its latest online/offline event is "back online"."""
    if not ids:
        return {}
    latest = (
        select(Event.device_id, func.max(Event.id).label("last_id"))
        .where(Event.device_id.in_(ids), Event.kind.in_(STATE_EVENT_KINDS))
        .group_by(Event.device_id)
        .subquery()
    )
    rows = db.execute(select(Event.device_id, Event.kind, Event.at).join(latest, Event.id == latest.c.last_id)).all()
    return {dev_id: as_utc(at) for dev_id, kind, at in rows if kind == "device_online" and dev_id is not None}


def _updater_alerts(db: Session, devices: list[Device], now: datetime) -> tuple[dict[str, Any], dict[str, Any]]:
    """(silent, failed) wanted alerts. Silent: online now, and no check-in for an hour counted from the later of
    the last check-in and the time the PC came online (a PC just switched on gets its first 5 minutes). Devices
    whose updater never checked in have no row and no alert (an older install without the updater)."""
    by_id = {d.id: d for d in devices}
    rows = (
        list(db.scalars(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id.in_(list(by_id))))) if by_id else []
    )
    online_ids = [r.device_id for r in rows if by_id[r.device_id].last_online_state == "online"]
    came_online = _online_since(db, online_ids)
    silent: dict[str, Any] = {}
    failed: dict[str, Any] = {}
    for r in rows:
        d = by_id[r.device_id]
        base = {"device_id": d.id, "room_id": d.room_id}
        if d.last_online_state == "online" and r.last_check_at is not None:
            last = as_utc(r.last_check_at)
            since = max(last, came_online.get(d.id, last))
            if now - since > UPDATER_SILENT_FOR:
                silent[f"updater_silent:{d.id}"] = dict(
                    severity="warning",
                    title=f"PC Helper updater silent on {d.hostname}",
                    summary="The PC is on, but its updater has not checked in with Orbit for over an hour (it "
                    "should every 15 minutes). Updates and repairs can't reach it. Restart Orbit services on the PC, "
                    "or run Orbit Setup again.",
                    detail={"last_check_at": iso(last), "version": r.reported_version or d.agent_version},
                    **base,
                )
        stuck = (
            r.status == "started" and r.last_report_at is not None and now - as_utc(r.last_report_at) > UPDATE_STUCK_FOR
        )
        if r.status in ("failed", "rejected") or stuck:
            err = (r.error or "").strip()
            if r.status == "rejected":
                title = f"PC Helper update refused on {d.hostname}"
                what = "The PC refused the update package (its signature or a file hash did not match)."
            elif stuck:
                title = f"PC Helper update stuck on {d.hostname}"
                what = "The update started over an hour ago and never finished."
            elif "roll" in err.lower():
                title = f"PC Helper update failed and was rolled back on {d.hostname}"
                what = "The update failed; the PC went back to its old version."
            else:
                title = f"PC Helper update failed on {d.hostname}"
                what = "The update failed."
            failed[f"update_failed:{d.id}"] = dict(
                severity="warning",
                title=title,
                summary=(f"{what} {err}".strip())[:1000],
                detail={
                    "status": "stuck" if stuck else r.status,
                    "target_version": r.target_version,
                    "installed_version": r.reported_version,
                    "reported_at": iso(as_utc(r.last_report_at)) if r.last_report_at else None,
                },
                **base,
            )
    return silent, failed


def _missing_alerts(db: Session, devices: list[Device], provider: Any, now: datetime) -> dict[str, Any]:
    """Zabbix silent, MeshCentral connected, for MONITORING_MISSING_FOR in a row (first seen kept in MISSING_SINCE)."""
    raw = provider.device_live(devices) if devices else {}
    found = _mesh_online_ids(db, devices, raw)
    row = db.get(AppSetting, MISSING_SINCE)
    old = row.value if row is not None and isinstance(row.value, dict) else {}
    since: dict[str, str] = {}
    want: dict[str, Any] = {}
    by_id = {d.id: d for d in devices}
    busy = updating_ids(db, list(found), now)
    for dev_id in found:
        first = parse_ts(str(old.get(str(dev_id)) or "")) or now
        since[str(dev_id)] = iso(first)
        if now - as_utc(first) < MONITORING_MISSING_FOR or dev_id in busy:
            continue
        d = by_id[dev_id]
        want[f"monitoring_missing:{dev_id}"] = dict(
            severity="warning",
            title=f"{d.hostname} is online, monitoring agent missing",
            summary="Remote control (MeshCentral) is connected, but the monitoring agent (Zabbix) sends nothing, so "
            "Orbit has no CPU, users, internet or software data for it. Run Orbit Setup again on the PC, or start the "
            '"Zabbix Agent 2" service.',
            device_id=d.id,
            room_id=d.room_id,
            at=first,
        )
    if since != old:
        if row is None:
            row = AppSetting(key=MISSING_SINCE)
            db.add(row)
        row.value = since
        row.updated_by = "alerts"
        row.updated_at = now
    return want


def sync_alerts(db: Session, devices: list[Device], now: datetime, provider: Any = None) -> None:
    """The Orbit health rules, run by alerts.sync_status for the approved agent devices. Each rule in its own
    savepoint: one failing part must not stop the others. Without a provider the monitoring rule keeps its alerts."""
    from .alerts import _reconcile

    try:
        with db.begin_nested():
            silent, failed = _updater_alerts(db, devices, now)
            _reconcile(db, "health.updater_silent", silent, reason="The updater checks in again (or the PC is off)")
            _reconcile(db, "health.update_failed", failed, reason="The PC reported a new update result")
    except Exception:
        log.exception("PC Helper updater alerts skipped")
    if provider is None:
        return
    try:
        with db.begin_nested():
            want = _missing_alerts(db, devices, provider, now)
            _reconcile(
                db, "health.monitoring_missing", want, reason="The monitoring agent reports again (or the PC is off)"
            )
    except Exception:
        log.exception("monitoring-agent-missing alerts skipped")
