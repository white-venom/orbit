"""Orbit health (request 117): is Orbit itself working on each PC? Alerts in the "Orbit health" group and the
Overview card (routers/alerts.py /alerts/health).

- Online, monitoring agent missing: Zabbix says the PC is silent while its MeshCentral agent is connected now
  (DESKTOP-1K5D4EI showed Offline while it was on and Remote worked). mesh_presence() makes such a PC "online" with
  monitoring_missing set, everywhere fleet_live() is used, so it is never counted or shown as Offline.
- PC Helper updater silent: the updater checks in every 15 minutes; online for over an hour without a check-in.
- PC Helper update failed, refused (bad signature or hash) or stuck at "started".
- PC Helper never checked in (request 142): online, remote control connected, no updater check-in at all for an hour.
- Orbit Doctor repair waiting a day (request 142, app/orbit_doctor.py): an Orbit Doctor check reached its 24 h wait.
- Online but remote control down: the existing rule pc.remote_link (app/alerts.py), shown in the same group.
- Orbit server errors pile up (request 149, app/server_errors.py): many in 15 minutes, or a new kind again and again.
The monitoring-missing, updater-silent and never-checked-in alerts get the autofix ladder (app/monitoring_autofix.py)
and say in their text what it already tried.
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
# Request 142: an online Windows PC with remote control whose updater never checked in for this long (PRIYANSHU-IT).
UPDATER_NEVER_FOR = timedelta(hours=1)
RULE_MM = "health.monitoring_missing"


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


AUTOFIX_WORDS = (
    " Orbit restarts its services and then repairs PC Helper by itself (trading PCs after the market close); you can "
    "also use Repair PC Helper on its page now."
)


def _tried(db: Session, key: str, rule: str) -> str:
    """What the autofix ladder already did for this alert (app/monitoring_autofix.py), as a sentence to append."""
    try:
        from .monitoring_autofix import tried_text

        text = tried_text(db, key, rule)
    except Exception:  # the alert text must never break the sync
        log.warning("autofix note skipped", exc_info=True)
        return ""
    return f" {text}" if text else ""


def _never_alerts(db: Session, devices: list[Device], have_row: set[int], now: datetime) -> dict[str, Any]:
    """ "PC Helper never checked in" (request 142, PRIYANSHU-IT): an approved, online Windows PC with the Orbit agent
    and connected remote control, without any updater check-in, for UPDATER_NEVER_FOR since it came online (or was
    approved). Its updater is missing or broken (an install from before the updater, or one cut off half-way)."""
    from .linux import is_linux
    from .rdp_clients import is_rdp_only
    from .remote import NO_REMOTE_TYPES
    from .remote_link import MeshView

    cands = [
        d
        for d in devices
        if d.id not in have_row
        and d.state == "approved"
        and d.discovered_by == "agent"
        and d.type not in NO_REMOTE_TYPES
        and d.mesh_node_id
        and d.last_online_state == "online"
        and not is_linux(d)
        and not is_rdp_only(d)
    ]
    if not cands:
        return {}
    view = MeshView.load(db, now)
    if not view.fresh:
        return {}
    cands = [d for d in cands if view.online(d.mesh_node_id)]
    came_online = _online_since(db, [d.id for d in cands])
    want: dict[str, Any] = {}
    for d in cands:
        starts = [t for t in (came_online.get(d.id), d.approved_at, d.created_at) if t is not None]
        since = max(as_utc(t) for t in starts) if starts else now
        if now - since <= UPDATER_NEVER_FOR:
            continue
        key = f"updater_never:{d.id}"
        want[key] = dict(
            severity="warning",
            title=f"PC Helper never checked in on {d.hostname}",
            summary=(
                "The PC is on and remote control works, but its PC Helper updater has never checked in with Orbit, "
                "so updates and repairs can't reach it (an old PC Helper without the updater, or an install cut off "
                "half-way). Use Repair PC Helper on its page; Orbit also does it by itself (trading PCs after the "
                "market close)." + _tried(db, key, "health.updater_never")
            )[:1000],
            detail={"version": d.agent_version, "online_since": iso(since)},
            device_id=d.id,
            room_id=d.room_id,
        )
    return want


def _updater_alerts(db: Session, devices: list[Device], now: datetime) -> tuple[dict[str, Any], dict[str, Any]]:
    """(silent, failed) wanted alerts. Silent: online now, and no check-in for an hour counted from the later of
    the last check-in and the time the PC came online (a PC just switched on gets its first 5 minutes). Devices
    whose updater never checked in have no row: "PC Helper never checked in" (_never_alerts) covers them."""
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
                key = f"updater_silent:{d.id}"
                silent[key] = dict(
                    severity="warning",
                    title=f"PC Helper updater silent on {d.hostname}",
                    summary=(
                        "The PC is on, but its updater has not checked in with Orbit for over an hour (it should "
                        "every 15 minutes). Updates and repairs can't reach it."
                        + AUTOFIX_WORDS
                        + _tried(db, key, "health.updater_silent")
                    )[:1000],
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
        key = f"monitoring_missing:{dev_id}"
        want[key] = dict(
            severity="warning",
            title=f"{d.hostname} is online, monitoring agent missing",
            summary=(
                "Remote control (MeshCentral) is connected, but the monitoring agent (Zabbix) sends nothing, so "
                "Orbit has no CPU, users, internet or software data for it." + AUTOFIX_WORDS + _tried(db, key, RULE_MM)
            )[:1000],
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
    try:
        with db.begin_nested():
            ids = [d.id for d in devices]
            have = (
                {
                    int(i)
                    for i in db.scalars(select(AgentUpdateStatus.device_id).where(AgentUpdateStatus.device_id.in_(ids)))
                }
                if ids
                else set()
            )
            never = _never_alerts(db, devices, have, now)
            _reconcile(
                db, "health.updater_never", never, reason="The updater checked in (or the PC is off, or remote is off)"
            )
    except Exception:
        log.exception("PC Helper never-checked-in alerts skipped")
    try:
        with db.begin_nested():
            from .orbit_doctor import backoff_alerts

            _reconcile(
                db, "health.doctor_backoff", backoff_alerts(devices, now), reason="Orbit Doctor's check works again"
            )
    except Exception:
        log.exception("Orbit Doctor alerts skipped")
    try:
        with db.begin_nested():
            from .monitoring_autofix import STUCK_RULE, stuck_alerts

            _reconcile(
                db, STUCK_RULE, stuck_alerts(db, devices, now), reason="The PC changed, or the 24 hours are over"
            )
    except Exception:
        log.exception("Orbit self-repair stuck alerts skipped")
    try:
        with db.begin_nested():
            from . import orbit_server

            orbit_server.sync_alerts(db)
    except Exception:
        log.exception("Orbit server resource alerts skipped")
    try:
        with db.begin_nested():
            from .server_errors import sync_alerts as server_error_alerts

            server_error_alerts(db, now)  # request 149: Orbit's own server errors pile up
    except Exception:
        log.exception("server error alerts skipped")
    try:
        with db.begin_nested():
            from .agent_uninstall import RULE_MISSING, missing_alerts

            _reconcile(
                db,
                RULE_MISSING,
                missing_alerts(db, devices, now),
                reason="PC Helper reports again, or the network no longer shows the PC",
            )
    except Exception:
        log.exception("PC Helper missing alerts skipped")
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
