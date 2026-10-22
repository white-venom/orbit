"""Autofix for "Online, monitoring agent missing" (request 140, 22 Oct 2026).

A PC whose monitoring agent (Orbit Monitor / Zabbix) went silent while its remote control (MeshCentral) stays connected
gets the "Restart Orbit services" script (routers/restart_services.py, request 116) by itself, so nobody has to press
the button. Seen on WIN-LPVG9A2P1IB after an interrupted PC Helper 0.7.1 install.

Rules, every AUTOFIX_SECONDS:
- only devices with an open health.monitoring_missing alert (raised after 15 minutes of the state, app/orbit_health.py);
- Windows PCs whose remote control is linked and online; trading PCs wait for the market close (market_hold);
- not while a PC Helper install runs or within 30 minutes after it (orbit_health.updating_ids);
- at most MAX_TRIES per alert, the second one RETRY_AFTER after the first; then the alert stays for a person to look;
- every try is an audit row (agent.restart_services, user "Orbit (autofix)") and an event on the device.
The tries are kept in the AppSetting TRIES_SETTING ({device id: [iso times]}) and dropped when the alert closes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .agent_updates import market_hold
from .alerts import OPEN
from .linux import is_linux
from .mesh import MeshError
from .models import Alert, AppSetting, AuditLog, Device, Event
from .orbit_health import updating_ids
from .remote import mesh_link
from .routers.restart_services import ACTION, SCRIPT, parse
from .timeutil import as_utc, iso, parse_ts, utcnow

log = logging.getLogger("orbit.autofix")

RULE = "health.monitoring_missing"
AUTOFIX_USER = "Orbit (autofix)"
TRIES_SETTING = "alerts.monitoring_autofix"
MAX_TRIES = 2
RETRY_AFTER = timedelta(hours=1)
AUTOFIX_SECONDS = 300.0


def _tries(db: Session) -> tuple[AppSetting | None, dict[str, list[str]]]:
    row = db.get(AppSetting, TRIES_SETTING)
    value = row.value if row is not None and isinstance(row.value, dict) else {}
    return row, {str(k): [str(t) for t in v] for k, v in value.items() if isinstance(v, list)}


def _save(db: Session, row: AppSetting | None, tries: dict[str, list[str]], now: datetime) -> None:
    if row is None:
        row = AppSetting(key=TRIES_SETTING)
        db.add(row)
    row.value = tries
    row.updated_by = "autofix"
    row.updated_at = now


def due(tries: list[str], now: datetime) -> bool:
    """Whether another try is allowed now: fewer than MAX_TRIES, and RETRY_AFTER since the last one."""
    times = [t for t in (parse_ts(x) for x in tries) if t is not None]
    if len(times) >= MAX_TRIES:
        return False
    return not times or now - as_utc(max(times)) >= RETRY_AFTER


def run_once(db: Session, mesh: Any, now: datetime | None = None) -> int:
    """One pass; returns how many PCs got the restart. Never raises for one PC's trouble."""
    now = now or utcnow()
    alerts = list(db.scalars(select(Alert).where(Alert.rule == RULE, Alert.status.in_(OPEN))))
    row, tries = _tries(db)
    wanted = {str(a.device_id) for a in alerts if a.device_id is not None}
    changed = False
    for k in [k for k in tries if k not in wanted]:  # the alert closed: its tries are forgotten
        del tries[k]
        changed = True
    sent = 0
    busy = updating_ids(db, [a.device_id for a in alerts if a.device_id is not None], now)
    for alert in alerts:
        d = db.get(Device, alert.device_id) if alert.device_id is not None else None
        if d is None or d.state != "approved" or is_linux(d) or not d.mesh_node_id:
            continue
        if d.id in busy:  # an install runs or just ended: a restart now could break it (WIN-LPVG9A2P1IB, 22 Oct)
            continue
        mine = tries.get(str(d.id), [])
        if not due(mine, now):
            continue
        link = mesh_link(db, d)
        if not link.linked or link.online is False:
            continue
        if market_hold(db, d, now):
            continue
        try:
            result = mesh.run_command(d.mesh_node_id, SCRIPT, shell="powershell", timeout_seconds=60)
            ok, said = parse(result)
            if not said and not ok:
                said = result.error or "The PC gave no answer"
        except MeshError as exc:
            ok, said = False, str(exc)[:200]
        except Exception:  # one PC's trouble never stops the others
            log.exception("monitoring autofix failed for %s", d.hostname)
            ok, said = False, "the restart could not be sent"
        mine = [*mine, iso(now)]
        tries[str(d.id)] = mine
        changed = True
        sent += 1
        db.add(
            AuditLog(
                user_id=None,
                username=AUTOFIX_USER,
                action=ACTION,
                target_type="device",
                target_id=d.id,
                detail={
                    "hostname": d.hostname,
                    "result": "ok" if ok else "failed",
                    "output": said[:500] or None,
                    "why": "online, monitoring agent missing",
                    "try": len(mine),
                },
                ip="",
            )
        )
        db.add(
            Event(
                severity="info" if ok else "warning",
                kind="monitoring_autofix",
                title=(
                    f"{d.hostname}: monitoring agent missing, Orbit restarted its services by itself (try {len(mine)}"
                    f" of {MAX_TRIES}){': ' + said if said else ''}"
                )[:255],
                device_id=d.id,
                room_id=d.room_id,
            )
        )
        log.info("monitoring autofix on %s (try %d): %s", d.hostname, len(mine), said)
    if changed:
        _save(db, row, tries, now)
    db.commit()
    return sent


async def autofix_loop(
    factory: sessionmaker[Session], mesh: Any, stop: asyncio.Event, interval: float = AUTOFIX_SECONDS
) -> None:
    def once() -> None:
        with factory() as db:
            try:
                run_once(db, mesh)
            except Exception:
                db.rollback()
                raise

    while not stop.is_set():
        with contextlib.suppress(TimeoutError):  # first pass a few minutes after start-up (Zabbix data settles)
            await asyncio.wait_for(stop.wait(), timeout=max(5.0, interval))
        if stop.is_set():
            break
        try:
            await asyncio.to_thread(once)
        except Exception:
            log.exception("monitoring autofix pass failed")
