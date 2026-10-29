"""The autofix ladder (request 140, widened by request 142 on 22 Oct 2026): some Orbit-health alerts get repairs by
themselves, one step after the other, before a person has to look.

The alerts and their steps (LADDER):
- "Online, monitoring agent missing" (health.monitoring_missing): Restart Orbit services, then Repair PC Helper.
  Seen on WIN-LPVG9A2P1IB after an interrupted PC Helper 0.7.1 install.
- "PC Helper updater silent" (health.updater_silent): Restart Orbit services, then Repair PC Helper. WIN-4MAVCETH9KR
  (0.2.6, silent since 13 Oct).
- "PC Helper never checked in" (health.updater_never): Repair PC Helper only (a restart doesn't bring a missing
  updater back). PRIYANSHU-IT.
Step 1, Restart Orbit services (routers/restart_services.py, request 116): at most MAX_RESTARTS per alert, RETRY_AFTER
apart. Step 2, Repair PC Helper (app/helper_repair.py): REPAIR_AFTER after the last restart, at most once per
REPAIR_EVERY per PC (whatever the alert). After the last step the alert stays for a person, and its text says what
Orbit tried (tried_text, used by app/orbit_health.py).

Rules for every step, every AUTOFIX_SECONDS:
- only devices with an open alert of these rules (raised after their own waiting times, app/orbit_health.py);
- approved Windows PCs whose remote control is linked and online;
- never while a PC Helper install runs or within 30 minutes after it (orbit_health.updating_ids);
- trading PCs only after the market close (market_hold): the step waits, it is not skipped;
- every step is an audit row (user "Orbit (autofix)") and an event on the device.
The tries are kept in the AppSetting TRIES_SETTING ({alert key: {"restart": [iso], "repair": [iso]}}), dropped when the
alert closes; the repairs per PC in REPAIRS_SETTING ({device id: iso}), kept for REPAIR_EVERY.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import update_hold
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
SILENT_RULE = "health.updater_silent"
NEVER_RULE = "health.updater_never"
RESTART, REPAIR = "restart", "repair"
# Which steps each alert gets, in order.
LADDER: dict[str, tuple[str, ...]] = {
    RULE: (RESTART, REPAIR),
    SILENT_RULE: (RESTART, REPAIR),
    NEVER_RULE: (REPAIR,),
}
WHY = {
    RULE: "online, monitoring agent missing",
    SILENT_RULE: "PC Helper updater silent",
    NEVER_RULE: "PC Helper never checked in",
}
AUTOFIX_USER = "Orbit (autofix)"
TRIES_SETTING = "alerts.monitoring_autofix"
REPAIRS_SETTING = "alerts.autofix_repairs"
MAX_TRIES = MAX_RESTARTS = 2
RETRY_AFTER = timedelta(hours=1)  # between two restarts
REPAIR_AFTER = timedelta(hours=1)  # from the last restart to the repair
MULTI_USER_TYPES = ("rdp_server", "shared_pc")  # their automatic repair waits for the market close


def _market_open(now: datetime) -> bool:
    from . import market_hours as mh

    return bool(mh.is_open(mh.default_for("NSE"), now))


REPAIR_EVERY = timedelta(hours=24)  # at most one automatic repair per PC in this time
AUTOFIX_SECONDS = 300.0

# Request 170 (DESKTOP-FK0LGJE, 26-29 Oct 2026: its monitoring froze every 25-60 minutes and each time stayed dark
# about 20 minutes: the alert waits 15 minutes, then this ladder): the quick monitor restart. A PC whose monitoring has
# been silent QUICK_AFTER while remote control is connected gets Orbit Monitor restarted (the WMI helper stopped first,
# Orbit Remote left alone: routers/restart_services.MONITOR_SCRIPT), at most every QUICK_EVERY and QUICK_PER_DAY times
# in 24 hours; the alert and the ladder above stay for what this doesn't fix. Same guards: approved Windows PCs, remote
# control linked and online, never during or just after a PC Helper install, trading PCs after the market close.
QUICK_AFTER = timedelta(minutes=5)
QUICK_EVERY = timedelta(minutes=15)
QUICK_PER_DAY = 12
QUICK_SETTING = "alerts.monitoring_quick_restarts"  # {device id: [iso times in the last 24 hours]}
QUICK_SECONDS = 60.0  # how often the quick check runs (the ladder keeps AUTOFIX_SECONDS)

Tries = dict[str, dict[str, list[str]]]


def _times(values: list[str]) -> list[datetime]:
    return [as_utc(t) for t in (parse_ts(x) for x in values) if t is not None]


def _load(db: Session, key: str) -> tuple[AppSetting | None, dict[str, Any]]:
    row = db.get(AppSetting, key)
    return row, dict(row.value) if row is not None and isinstance(row.value, dict) else {}


def _tries(db: Session) -> tuple[AppSetting | None, Tries]:
    row, raw = _load(db, TRIES_SETTING)
    out: Tries = {}
    for k, v in raw.items():
        if isinstance(v, list):  # before request 142: {device id: [restart times]} for monitoring_missing
            out[f"monitoring_missing:{k}"] = {RESTART: [str(t) for t in v], REPAIR: []}
        elif isinstance(v, dict):
            out[str(k)] = {s: [str(t) for t in v.get(s) or [] if t] for s in (RESTART, REPAIR)}
    return row, out


def _save(db: Session, row: AppSetting | None, key: str, value: dict[str, Any], now: datetime) -> None:
    if row is None:
        row = AppSetting(key=key)
        db.add(row)
    row.value = value
    row.updated_by = "autofix"
    row.updated_at = now


def due(tries: list[str], now: datetime) -> bool:
    """Whether another restart is allowed now: fewer than MAX_RESTARTS, and RETRY_AFTER since the last one."""
    times = _times(tries)
    if len(times) >= MAX_RESTARTS:
        return False
    return not times or now - max(times) >= RETRY_AFTER


# Stop on repeated identical failures (0.6.18, after WIN-LPVG9A2P1IB retried 11 times, 22-23 Oct): a step that fails
# twice in a row with the same error stops for that PC, and ONE clear health alert (health.autofix_stuck) says what to
# do. The record lives in STUCK_SETTING {"<device id>:<step>": {...}} and outlives the alert it was for (alerts
# close and reopen while the PC stays broken). It ends when the PC changed (restarted, new PC Helper version,
# someone pressed the same button by hand) or after STUCK_FOR.
STUCK_SETTING = "alerts.autofix_stuck"
STUCK_RULE = "health.autofix_stuck"
STUCK_AFTER = 2  # the same failure this many times in a row
STUCK_FOR = timedelta(hours=24)
MANUAL_ACTION = {RESTART: ACTION, REPAIR: "agent.repair_helper"}
NEXT_STEP_TEXT = {
    RESTART: (
        "restart the PC after office hours (a stuck Orbit Monitor only goes away at a restart); Orbit tries again by "
        "itself after that, or in 24 hours"
    ),
    REPAIR: (
        "press Repair PC Helper on the PC's page and read the job result, or look at the PC; Orbit tries again by "
        "itself in 24 hours"
    ),
}


def _short(said: str) -> str:
    text = " ".join((said or "").split())
    return (text or "no answer from the PC")[:200]


def _error_key(said: str) -> str:
    from .agent_auto import error_key

    return error_key(said)


def note_result(
    stuck: dict[str, Any], d: Device, step: str, ok: bool, said: str, now: datetime
) -> dict[str, Any] | None:
    """Keep the failure record of one step on one PC; returns the entry when this try made it stop (else None)."""
    key = f"{d.id}:{step}"
    if ok:
        stuck.pop(key, None)
        return None
    ek = _error_key(said)
    prev = stuck.get(key)
    count = int(prev.get("count") or 0) + 1 if prev and prev.get("error") == ek else 1
    entry = {
        "device_id": d.id,
        "step": step,
        "error": ek,
        "text": _short(said),
        "count": count,
        "at": iso(now),
        "stopped": count >= STUCK_AFTER,
        "boot": update_hold.boot_of(d),
        "agent": d.agent_version,
    }
    stuck[key] = entry
    return entry if entry["stopped"] and not (prev and prev.get("stopped")) else None


def _changed_since(db: Session, d: Device, e: dict[str, Any], now: datetime) -> bool:
    """Whether the PC changed since the failure record was written (so a new try is worth it)."""
    at = parse_ts(str(e.get("at") or ""))
    if at is None or now - as_utc(at) >= STUCK_FOR:
        return True
    old_boot, new_boot = e.get("boot"), update_hold.boot_of(d)
    if old_boot and new_boot and not update_hold._same_boot(old_boot, new_boot):
        return True
    if e.get("agent") and d.agent_version and e.get("agent") != d.agent_version:
        return True
    action = MANUAL_ACTION.get(str(e.get("step")))
    if action is None:
        return False
    by_hand = db.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.action == action,
            AuditLog.target_id == d.id,
            AuditLog.username != AUTOFIX_USER,
            AuditLog.at > as_utc(at),
        )
        .limit(1)
    )
    return by_hand is not None


def release_stuck(db: Session, stuck: dict[str, Any], now: datetime) -> bool:
    """Drop the records whose PC changed (or that are old enough); True when something was dropped."""
    gone = False
    for key in list(stuck):
        e = stuck[key]
        d = db.get(Device, int(e.get("device_id") or 0)) if isinstance(e, dict) else None
        if d is None or d.retired_at is not None or _changed_since(db, d, e, now):
            del stuck[key]
            gone = True
    return gone


def stuck_alerts(db: Session, devices: list[Device], now: datetime) -> dict[str, dict[str, Any]]:
    """The health.autofix_stuck alerts wanted now: one per PC with a stopped step."""
    _, stuck = _load(db, STUCK_SETTING)
    by_id = {d.id: d for d in devices}
    want: dict[str, dict[str, Any]] = {}
    for e in stuck.values():
        if not isinstance(e, dict) or not e.get("stopped"):
            continue
        d = by_id.get(int(e.get("device_id") or 0))
        if d is None or _changed_since(db, d, e, now):
            continue
        step = str(e.get("step"))
        word = "restarting its Orbit services" if step == RESTART else "repairing PC Helper"
        want[f"autofix_stuck:{d.id}"] = dict(
            severity="warning",
            title=f"{d.hostname}: self-repair can't fix this"[:255],
            summary=(
                f"{d.hostname}: self-repair can't fix this (tried {e.get('count')} times): {e.get('text')}. "
                f"Next step: {NEXT_STEP_TEXT.get(step, 'a person has to look at the PC')}."
            )[:1000],
            detail={
                "step": step,
                "tries": e.get("count"),
                "last_error": e.get("text"),
                "last_try_at": e.get("at"),
                "tried": word,
            },
            device_id=d.id,
            room_id=d.room_id,
            at=now,
        )
    return want


def next_step(
    rule: str,
    mine: dict[str, list[str]],
    last_repair: datetime | None,
    now: datetime,
    skip: frozenset[str] = frozenset(),
) -> str | None:
    """The step this alert takes now (restart | repair), or None (waiting, or every step was tried). Steps in `skip`
    (stopped after repeated identical failures) are left out, so the ladder moves on to the next one."""
    steps = LADDER.get(rule, ())
    restarts = _times(mine.get(RESTART, []))
    if RESTART in steps and RESTART not in skip and len(restarts) < MAX_RESTARTS:
        return RESTART if due(mine.get(RESTART, []), now) else None
    if REPAIR in steps and REPAIR not in skip and not mine.get(REPAIR):
        if restarts and now - max(restarts) < REPAIR_AFTER:
            return None
        if last_repair is not None and now - last_repair < REPAIR_EVERY:
            return None
        return REPAIR
    return None


def _ist(t: datetime) -> str:
    from .market_hours import IST

    return as_utc(t).astimezone(IST).strftime("%d %b %H:%M").lstrip("0") + " IST"


def tried_text(db: Session, alert_key: str, rule: str) -> str:
    """What the autofix did for this alert so far, in one or two sentences ("" when nothing yet). Read by
    app/orbit_health.py for the alert's text."""
    _, tries = _tries(db)
    mine = tries.get(alert_key) or {}
    restarts, repairs = _times(mine.get(RESTART, [])), _times(mine.get(REPAIR, []))
    if not restarts and not repairs:
        return ""
    done: list[str] = []
    if restarts:
        done.append("restarted its Orbit services at " + " and ".join(_ist(t) for t in restarts))
    if repairs:
        done.append("started Repair PC Helper at " + _ist(repairs[-1]) + " (Jobs shows the result)")
    steps = LADDER.get(rule, ())
    left = (RESTART in steps and len(restarts) < MAX_RESTARTS) or (REPAIR in steps and not repairs)
    end = " Next it tries the next step by itself." if left else " Every automatic step was tried: it needs a person."
    return "Orbit already " + ", then ".join(done) + "." + end


def _restart(db: Session, mesh: Any, d: Device) -> tuple[bool, str]:
    try:
        result = mesh.run_command(d.mesh_node_id, SCRIPT, shell="powershell", timeout_seconds=60)
        ok, said = parse(result)
        if not said and not ok:
            said = result.error or "The PC gave no answer"
        update_hold.note_sidestep(db, d, said, AUTOFIX_USER, utcnow())  # a side-step holds PC Helper updates
    except MeshError as exc:
        ok, said = False, str(exc)[:200]
    except Exception:  # one PC's trouble never stops the others
        log.exception("monitoring autofix failed for %s", d.hostname)
        ok, said = False, "the restart could not be sent"
    return ok, said


def _repair(db: Session, settings: Any, d: Device, rule: str, now: datetime) -> tuple[bool, str] | None:
    """Make the repair job; None when it must wait (offline, market hours, an install runs, a repair is open)."""
    from . import helper_repair as hr

    if settings is None:
        return None
    try:
        installer = hr.check(db, settings, d, now)
    except hr.RepairRefusedError as exc:
        if exc.code == "no_installer":
            return False, exc.detail
        return None
    if hr.open_repair(db, d.id, now) is not None:
        return None
    job = hr.make_job(db, d, installer, None, created_by=AUTOFIX_USER, why=WHY.get(rule, rule))
    return True, f"Repair PC Helper {installer.version} started (job {job.id})"


def run_once(db: Session, mesh: Any, now: datetime | None = None, settings: Any = None) -> int:
    """One pass; returns how many steps were taken (restarts sent + repairs started). Never raises for one PC's
    trouble. Without settings the repair step waits (tests and old callers)."""
    now = now or utcnow()
    alerts = list(db.scalars(select(Alert).where(Alert.rule.in_(list(LADDER)), Alert.status.in_(OPEN))))
    row, tries = _tries(db)
    rep_row, repairs = _load(db, REPAIRS_SETTING)
    wanted = {a.key for a in alerts}
    changed = False
    for k in [k for k in tries if k not in wanted]:  # the alert closed: its tries are forgotten
        del tries[k]
        changed = True
    for k in [k for k, v in repairs.items() if (t := parse_ts(str(v))) is None or now - as_utc(t) >= REPAIR_EVERY]:
        del repairs[k]
        changed = True
    _, quick_raw = _load(db, QUICK_SETTING)
    quick = {str(k): [str(x) for x in v] for k, v in quick_raw.items() if isinstance(v, list)}
    stuck_row, stuck = _load(db, STUCK_SETTING)
    if release_stuck(db, stuck, now):
        changed = True
    stuck_changed = False
    sent = 0
    busy = updating_ids(db, [a.device_id for a in alerts if a.device_id is not None], now)
    for alert in sorted(alerts, key=lambda a: a.id):
        d = db.get(Device, alert.device_id) if alert.device_id is not None else None
        if d is None or d.state != "approved" or is_linux(d) or not d.mesh_node_id:
            continue
        if d.id in busy:  # an install runs or just ended: a restart now could break it (WIN-LPVG9A2P1IB, 22 Oct)
            continue
        mine = tries.get(alert.key) or {RESTART: [], REPAIR: []}
        last = parse_ts(str(repairs.get(str(d.id)) or ""))
        stopped = frozenset(s for s in (RESTART, REPAIR) if (stuck.get(f"{d.id}:{s}") or {}).get("stopped"))
        step = next_step(alert.rule, mine, as_utc(last) if last else None, now, stopped)
        if step is None:
            continue
        if step == RESTART and alert.rule == RULE and not quick_due(quick.get(str(d.id), []), now):
            continue  # the quick monitor restart (request 170) restarted it a moment ago: give that time to work
        link = mesh_link(db, d)
        if not link.linked or link.online is False:
            continue
        if market_hold(db, d, now):
            continue
        if step == REPAIR and d.type in MULTI_USER_TYPES and _market_open(now):
            # An RDP server or shared PC has many people signed in: Repair PC Helper restarts the helpers in their
            # sessions, so it waits for the market close like a trading PC (the restart step stays immediate).
            continue
        why = WHY.get(alert.rule, alert.rule)
        if step == RESTART:
            ok, said = _restart(db, mesh, d)
            action, words = ACTION, "Orbit restarted its services by itself"
        else:
            res = _repair(db, settings, d, alert.rule, now)
            if res is None:
                continue
            ok, said = res
            action, words = "agent.repair_helper", "Orbit started Repair PC Helper by itself"
            if ok:
                repairs[str(d.id)] = iso(now)
        mine = {**mine, step: [*mine.get(step, []), iso(now)]}
        tries[alert.key] = mine
        stopped_now = note_result(stuck, d, step, ok, said, now)
        stuck_changed = True
        if stopped_now is not None:
            db.add(
                Event(
                    severity="warning",
                    kind="monitoring_autofix",
                    title=(f"{d.hostname}: self-repair stopped after {stopped_now['count']} identical failures")[:255],
                    device_id=d.id,
                    room_id=d.room_id,
                )
            )
        changed = True
        sent += 1
        n = len(mine[step])
        of = f" (try {n} of {MAX_RESTARTS})" if step == RESTART else ""
        db.add(
            AuditLog(
                user_id=None,
                username=AUTOFIX_USER,
                action=action,
                target_type="device",
                target_id=d.id,
                detail={
                    "hostname": d.hostname,
                    "result": "ok" if ok else "failed",
                    "output": said[:500] or None,
                    "why": why,
                    "step": step,
                    "try": n,
                },
                ip="",
            )
        )
        db.add(
            Event(
                severity="info" if ok else "warning",
                kind="monitoring_autofix",
                title=(f"{d.hostname}: {why}, {words}{of}{': ' + said if said else ''}")[:255],
                device_id=d.id,
                room_id=d.room_id,
            )
        )
        log.info("autofix %s on %s (%s): %s", step, d.hostname, why, said)
    if changed:
        _save(db, row, TRIES_SETTING, tries, now)
        _save(db, rep_row, REPAIRS_SETTING, repairs, now)
    if changed or stuck_changed:
        _save(db, stuck_row, STUCK_SETTING, stuck, now)
    db.commit()
    return sent


def quick_due(times: list[str], now: datetime) -> bool:
    """Whether a quick monitor restart may run now: under QUICK_PER_DAY in 24 hours, QUICK_EVERY since the last."""
    recent = [t for t in _times(times) if now - t < timedelta(hours=24)]
    if len(recent) >= QUICK_PER_DAY:
        return False
    return not recent or now - max(recent) >= QUICK_EVERY


def quick_once(db: Session, mesh: Any, now: datetime | None = None) -> int:
    """One quick pass (request 170): restarts Orbit Monitor on PCs whose monitoring has been silent QUICK_AFTER while
    remote control is on (orbit_health.MISSING_SINCE). Returns how many restarts were sent. Never raises for one PC."""
    from .orbit_health import MISSING_SINCE
    from .routers.restart_services import MONITOR_SCRIPT

    now = now or utcnow()
    since_row = db.get(AppSetting, MISSING_SINCE)
    since = since_row.value if since_row is not None and isinstance(since_row.value, dict) else {}
    row, done = _load(db, QUICK_SETTING)
    # Forget what is older than a day, and PCs that report again.
    kept = {
        k: [iso(t) for t in _times([str(x) for x in v]) if now - t < timedelta(hours=24)]
        for k, v in done.items()
        if isinstance(v, list)
    }
    kept = {k: v for k, v in kept.items() if v}
    changed = kept != done
    silent = []
    for k, first in since.items():
        t = parse_ts(str(first))
        if t is not None and now - as_utc(t) >= QUICK_AFTER and str(k).isdigit():
            silent.append(int(k))
    busy = updating_ids(db, silent, now) if silent else set()
    sent = 0
    for dev_id in sorted(silent):
        mine = kept.get(str(dev_id), [])
        if dev_id in busy or not quick_due(mine, now):
            continue
        d = db.get(Device, dev_id)
        if d is None or d.state != "approved" or is_linux(d) or not d.mesh_node_id:
            continue
        link = mesh_link(db, d)
        if not link.linked or link.online is False or market_hold(db, d, now):
            continue
        try:
            result = mesh.run_command(d.mesh_node_id, MONITOR_SCRIPT, shell="powershell", timeout_seconds=60)
            ok, said = parse(result)
            if not said and not ok:
                said = result.error or "The PC gave no answer"
            update_hold.note_sidestep(db, d, said, AUTOFIX_USER, utcnow())
        except MeshError as exc:
            ok, said = False, str(exc)[:200]
        except Exception:  # one PC's trouble never stops the others
            log.exception("quick monitor restart failed for %s", d.hostname)
            ok, said = False, "the restart could not be sent"
        kept[str(dev_id)] = [*mine, iso(now)]
        changed = True
        sent += 1
        n = len(kept[str(dev_id)])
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
                    "why": "monitoring silent for 5 minutes (quick monitor restart)",
                    "step": "quick_restart",
                    "today": n,
                },
                ip="",
            )
        )
        db.add(
            Event(
                severity="info" if ok else "warning",
                kind="monitoring_autofix",
                title=(
                    f"{d.hostname}: monitoring silent for 5 minutes, Orbit restarted Orbit Monitor by itself "
                    f"({n} today){': ' + said if said else ''}"
                )[:255],
                device_id=d.id,
                room_id=d.room_id,
            )
        )
        log.info("quick monitor restart on %s: %s", d.hostname, said)
    if changed:
        _save(db, row, QUICK_SETTING, kept, now)
    db.commit()
    return sent


async def autofix_loop(
    factory: sessionmaker[Session],
    mesh: Any,
    stop: asyncio.Event,
    interval: float = AUTOFIX_SECONDS,
    settings: Any = None,
) -> None:
    def once() -> None:
        with factory() as db:
            try:
                run_once(db, mesh, settings=settings)
            except Exception:
                db.rollback()
                raise
        with factory() as db:  # request 142: old MeshCentral nodes replaced by a newer one (at most once an hour)
            try:
                from . import mesh_cleanup

                mesh_cleanup.run_once(db, mesh)
            except Exception:
                db.rollback()
                log.exception("old MeshCentral node clean-up failed")
        if settings is not None:
            with factory() as db:  # request 152: Dashboard PCs still waiting (or failed): one try per PC per 30 minutes
                try:
                    from . import dashboard_pcs

                    dashboard_pcs.run_once(db, mesh, settings)
                except Exception:
                    db.rollback()
                    log.exception("Dashboard PCs: the retry round failed")

    def quick() -> None:
        with factory() as db:
            try:
                quick_once(db, mesh)
            except Exception:
                db.rollback()
                raise

    # The quick monitor restart (request 170) every QUICK_SECONDS; the ladder and the clean-ups every `interval`.
    tick = max(5.0, min(interval, QUICK_SECONDS))
    first = True
    since_full = 0.0
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):  # first pass a few minutes after start-up (Zabbix data settles)
            await asyncio.wait_for(stop.wait(), timeout=max(5.0, interval) if first else tick)
        if stop.is_set():
            break
        since_full += max(5.0, interval) if first else tick
        first = False
        try:
            await asyncio.to_thread(quick)
        except Exception:
            log.exception("quick monitor restart pass failed")
        if since_full < max(5.0, interval):
            continue
        since_full = 0.0
        try:
            await asyncio.to_thread(once)
        except Exception:
            log.exception("monitoring autofix pass failed")
