"""PC data from agent 0.2.4 (Phase 2b): work hours and app usage (orbit.activity), USB devices, crashes and admin
account changes (orbit.events), read from Zabbix into user_activity_days, app_usage_days and device_events.

The loop (zabbix mode, every 5 minutes, its own DB session, errors logged and retried next time):

- orbit.activity: each value is TODAY's totals so far (IST day) per Windows user. The values since the previous run
  are read from the item history (the first run after a start: only the latest value) and the newest per device
  and day overwrites that day's rows: user_activity_days (first / last activity, active / idle seconds) and
  app_usage_days (seconds per app). Nothing is added up here, so a value read twice never counts twice. An app that
  dropped out of the agent's top 50 keeps its last stored seconds.
- orbit.events: each value holds only the events that are new since the agent's previous run (like orbit.logons),
  so the history since the previous run is read (the first run after a start looks back 24 hours) and each event
  is stored once per device and `key` (unique in the table).
- local admins: Device.security.local_admins (kept up to date from orbit.security by the Zabbix sync) is compared
  with the list seen last time (a snapshot per device in app_settings, key "pc_data.local_admins"). The first list
  of a device is only remembered. A new member adds an `admin_added` device event plus an Event (warning)
  "New admin account on <PC>: <name>"; a member that is gone adds `admin_removed`.
- once a day: rows older than the Data kept settings are removed (app/retention.py: work hours and app usage 400
  days, PC events 365 by default).

Demo mode runs no loop: app/demo_pc_data.py seeds 30 days of rows instead.

Reading (routers/pc_data.py): `activity_view` (days x users, with the reports.work_hours / reports.app_usage rule)
and `event_list`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from . import pc_inventory
from .agent_updates import agent_version_for
from .config import Settings
from .data_usage import ist_today
from .linux import is_linux
from .models import AppSetting, AppUsageDay, Device, DeviceEvent, Event, UserActivityDay
from .providers.base import Provider
from .timeutil import parse_ts, utcnow
from .usb_events import usb_title

log = logging.getLogger("orbit.pc_data")

KEY_ACTIVITY = "orbit.activity"
KEY_EVENTS = "orbit.events"
VALUE_TYPE_TEXT = 4
LOOP_SECONDS = 300
HISTORY_OVERLAP = 90  # seconds read again at the start of each window (values that arrived late)
EVENTS_FIRST_LOOKBACK = 24 * 3600
MIN_AGENT = "0.2.4"
ADMIN_SNAPSHOT_KEY = "pc_data.local_admins"

KEY_USB = "orbit.usb"  # same value shape as orbit.events (collectors/usb.ps1, docs/usb-events.md)
AGENT_EVENT_KINDS = (
    "usb_connected",
    "usb_removed",
    "usb_at_boot",
    "usb_unseen",
    "bsod",
    "app_crash",
    "app_hang",
)
ADMIN_EVENT_KINDS = ("admin_added", "admin_removed")
HARDWARE_EVENT_KINDS = ("hw_changed",)  # written by app/hw_change.py
EVENT_KINDS = AGENT_EVENT_KINDS + ADMIN_EVENT_KINDS + HARDWARE_EVENT_KINDS
DEFAULT_TITLES = {
    "usb_connected": "USB drive connected",
    "usb_removed": "USB device unplugged",
    "usb_at_boot": "USB device was plugged in while the PC was off",
    "usb_unseen": "USB device was plugged in and removed while Orbit was not watching",
    "bsod": "Blue screen",
    "app_crash": "App crashed",
    "app_hang": "App stopped responding",
}
MAX_APPS_PER_USER = 50
MAX_DETAIL_KEYS = 20
DAY_SECONDS = 86400
_DETAIL_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def agent_at_least(version: str | None, minimum: str = MIN_AGENT) -> bool:
    """True when an agent version like "0.2.4" is at least `minimum` (unknown / odd versions: False)."""

    def parts(v: str) -> tuple[int, ...] | None:
        m = re.fullmatch(r"(\d{1,4})\.(\d{1,4})\.(\d{1,6})", (v or "").strip())
        return tuple(int(x) for x in m.groups()) if m else None

    have, want = parts(version or ""), parts(minimum)
    return have is not None and want is not None and have >= want


# ---- Parsing agent values (pure) -------------------------------------------------------------------------------


def _json(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except ValueError:
        return None


def _ts(value: Any) -> datetime | None:
    return parse_ts(value) if isinstance(value, str) else None


def _seconds(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return 0
    return max(0, min(DAY_SECONDS, n))


def parse_activity(value: Any) -> tuple[date, list[dict[str, Any]]] | None:
    """One orbit.activity value -> (IST day, users). Users with the same name (two accounts called "admin", or a
    name in two cases) are added up; apps are merged by lower-case process name, most used first."""
    data = _json(value)
    if not isinstance(data, dict):
        return None
    try:
        day = date.fromisoformat(str(data.get("day") or ""))
    except ValueError:
        return None
    merged: dict[str, dict[str, Any]] = {}
    for u in data.get("users") or []:
        if not isinstance(u, dict):
            continue
        name = pc_inventory.clip(u.get("username"), 128)
        if not name:
            continue
        cur = merged.setdefault(
            name.lower(), {"username": name, "first": None, "last": None, "active": 0, "idle": 0, "apps": {}}
        )
        first, last = _ts(u.get("first_active_at")), _ts(u.get("last_active_at"))
        if first is not None and (cur["first"] is None or first < cur["first"]):
            cur["first"] = first
        if last is not None and (cur["last"] is None or last > cur["last"]):
            cur["last"] = last
        cur["active"] += _seconds(u.get("active_seconds"))
        cur["idle"] += _seconds(u.get("idle_seconds"))
        for a in (u.get("apps") or [])[:200] if isinstance(u.get("apps"), list) else []:
            if not isinstance(a, dict):
                continue
            app = pc_inventory.clip(a.get("app"), 128)
            if not app:
                continue
            slot = cur["apps"].setdefault(app.lower(), {"title": None, "seconds": 0})
            slot["seconds"] = min(DAY_SECONDS, slot["seconds"] + _seconds(a.get("seconds")))
            slot["title"] = slot["title"] or pc_inventory.clip(a.get("title"), 160)
    users = []
    for cur in merged.values():
        apps = sorted(
            ({"app": k, "title": v["title"], "seconds": v["seconds"]} for k, v in cur["apps"].items() if v["seconds"]),
            key=lambda x: (-x["seconds"], x["app"]),
        )[:MAX_APPS_PER_USER]
        users.append(
            {
                "username": cur["username"],
                "first_active_at": cur["first"],
                "last_active_at": cur["last"],
                "active_seconds": min(DAY_SECONDS, cur["active"]),
                "idle_seconds": min(DAY_SECONDS, cur["idle"]),
                "apps": apps,
            }
        )
    return day, users


def _clean_detail(raw: Any) -> dict[str, Any]:
    """Only short scalar values with simple names: an event's detail is shown as a few key/value lines."""
    out: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if len(out) >= MAX_DETAIL_KEYS or not isinstance(k, str) or not _DETAIL_KEY.match(k):
            continue
        if v is None or isinstance(v, bool):
            out[k] = v
        elif isinstance(v, (int, float)):
            out[k] = v if abs(v) < 1e15 else None
        elif isinstance(v, str):
            out[k] = pc_inventory.clip(v, 300)
    return out


def parse_events(value: Any) -> list[dict[str, Any]]:
    """One orbit.events value -> the valid events in it. Keys starting with "admin" belong to the backend."""
    data = _json(value)
    raw = data.get("events") if isinstance(data, dict) else data
    out = []
    for e in (raw or [])[:500] if isinstance(raw, list) else []:
        if not isinstance(e, dict) or e.get("kind") not in AGENT_EVENT_KINDS:
            continue
        at = _ts(e.get("at"))
        key = pc_inventory.clip(e.get("key"), 120)
        if at is None or not key or key.lower().startswith("admin"):
            continue
        kind = str(e["kind"])
        detail = _clean_detail(e.get("detail"))
        # USB events: the dashboard's own plain wording (app/usb_events.py); old 0.2.4 rows keep the agent's title.
        title = usb_title(kind, detail, at) or pc_inventory.clip(e.get("title"), 255) or DEFAULT_TITLES[kind]
        out.append(
            {
                "kind": kind,
                "at": at,
                "title": title[:255],
                "detail": detail,
                "key": key,
            }
        )
    return out


# ---- Storing -----------------------------------------------------------------------------------------------------


def store_activity(db: Session, device_id: int, day: date, users: list[dict[str, Any]], now: datetime) -> int:
    """Overwrite one device's rows of one IST day with an orbit.activity value. Returns the user rows written."""
    if not users:
        return 0
    rows = {
        r.username.lower(): r
        for r in db.scalars(
            select(UserActivityDay).where(UserActivityDay.device_id == device_id, UserActivityDay.day == day)
        ).all()
    }
    app_rows = {
        (r.username.lower(), r.app): r
        for r in db.scalars(select(AppUsageDay).where(AppUsageDay.device_id == device_id, AppUsageDay.day == day)).all()
    }
    for u in users:
        row = rows.get(u["username"].lower())
        if row is None:
            row = UserActivityDay(device_id=device_id, day=day, username=u["username"])
            db.add(row)
            rows[u["username"].lower()] = row
        row.first_active_at = u["first_active_at"]
        row.last_active_at = u["last_active_at"]
        row.active_seconds = int(u["active_seconds"])
        row.idle_seconds = int(u["idle_seconds"])
        row.updated_at = now
        for a in u["apps"]:
            key = (row.username.lower(), a["app"])
            ar = app_rows.get(key)
            if ar is None:
                ar = AppUsageDay(device_id=device_id, day=day, username=row.username, app=a["app"])
                db.add(ar)
                app_rows[key] = ar
            ar.app_title = a["title"]
            ar.seconds = int(a["seconds"])
            ar.updated_at = now
    return len(users)


def store_events(db: Session, device_id: int, events: list[dict[str, Any]], now: datetime) -> int:
    """Insert the events this device has not got yet (by key). Returns how many were added."""
    if not events:
        return 0
    keys = {e["key"] for e in events}
    have = set(
        db.scalars(select(DeviceEvent.key).where(DeviceEvent.device_id == device_id, DeviceEvent.key.in_(keys))).all()
    )
    added = 0
    for e in events:
        if e["key"] in have:
            continue
        have.add(e["key"])
        db.add(
            DeviceEvent(
                device_id=device_id,
                at=e["at"],
                kind=e["kind"],
                title=e["title"],
                detail=e["detail"],
                key=e["key"],
                created_at=now,
            )
        )
        added += 1
    return added


def _admin_key(kind: str, name: str, now: datetime) -> str:
    digest = hashlib.sha1(name.lower().encode("utf-8")).hexdigest()[:16]
    return f"{kind}:{int(now.timestamp())}:{digest}"


def diff_admins(db: Session, now: datetime | None = None) -> int:
    """Compare every agent device's local admin list with the list seen last time. Returns the changes found."""
    now = now or utcnow()
    row = db.get(AppSetting, ADMIN_SNAPSHOT_KEY)
    snap: dict[str, Any] = dict(row.value) if row is not None and isinstance(row.value, dict) else {}
    new_snap: dict[str, list[str]] = {}
    changes = 0
    devices = db.scalars(
        select(Device).where(Device.discovered_by == "agent", Device.state != "retired").order_by(Device.id)
    ).all()
    for d in devices:
        sec = d.security if isinstance(d.security, dict) else {}
        admins = pc_inventory.local_admins(sec.get("local_admins")) if "local_admins" in sec else None
        key = str(d.id)
        prev = snap.get(key)
        if admins is None:
            if isinstance(prev, list):
                new_snap[key] = [str(n) for n in prev]  # not readable this time: keep the last known list
            continue
        cur = {a["name"].lower(): a for a in admins}
        new_snap[key] = sorted(a["name"] for a in admins)
        if not isinstance(prev, list):
            continue  # first list of this device: remember it, nothing to compare with
        before = {str(n).lower(): str(n) for n in prev}
        label = f"{d.hostname} ({d.alias})" if d.alias else d.hostname
        for lname in sorted(set(cur) - set(before)):
            a = cur[lname]
            db.add(
                DeviceEvent(
                    device_id=d.id,
                    at=now,
                    kind="admin_added",
                    title=f"New admin account: {a['name']}"[:255],
                    detail={"name": a["name"], "kind": a["kind"], "source": a["source"]},
                    key=_admin_key("admin_added", a["name"], now),
                    created_at=now,
                )
            )
            db.add(
                Event(
                    at=now,
                    severity="warning",
                    kind="admin_added",
                    title=f"New admin account on {label}: {a['name']}"[:255],
                    device_id=d.id,
                )
            )
            changes += 1
        for lname in sorted(set(before) - set(cur)):
            name = before[lname]
            db.add(
                DeviceEvent(
                    device_id=d.id,
                    at=now,
                    kind="admin_removed",
                    title=f"Admin account removed: {name}"[:255],
                    detail={"name": name},
                    key=_admin_key("admin_removed", name, now),
                    created_at=now,
                )
            )
            changes += 1
    if new_snap != snap:
        if row is None:
            row = AppSetting(key=ADMIN_SNAPSHOT_KEY)
            db.add(row)
        row.value = new_snap
        row.updated_by = "orbit"
        row.updated_at = now
    return changes


def prune(db: Session, now: datetime | None = None) -> int:
    """Work hours, app usage and PC events older than the Data kept settings (app/retention.py, in batches; the
    nightly clean-up does the same in both modes)."""
    from .retention import prune_pc_data

    return prune_pc_data(db, now)


# ---- The Zabbix run ------------------------------------------------------------------------------------------------


@dataclass
class PcDataState:
    """Zabbix clocks of the previous run (None until the first run after a backend start)."""

    activity_since: int | None = None
    events_since: int | None = None


@dataclass
class PcDataResult:
    devices: int = 0
    activity_users: int = 0
    events_added: int = 0
    admin_changes: int = 0


def _clock(item: dict[str, Any]) -> int:
    try:
        return int(item.get("lastclock") or 0)
    except (TypeError, ValueError):
        return 0


def run_zabbix_pc_data(db: Session, client: Any, state: PcDataState, now: datetime | None = None) -> PcDataResult:
    """One run: activity + events from Zabbix for every agent device, then the local admin comparison."""
    now = now or utcnow()
    now_ts = int(now.timestamp())
    res = PcDataResult()
    devices = db.scalars(
        select(Device).where(
            Device.zabbix_host_id.is_not(None), Device.state != "retired", Device.discovered_by == "agent"
        )
    ).all()
    by_host = {str(d.zabbix_host_id): d for d in devices}
    res.devices = len(by_host)
    if by_host:
        items = client.item_get(hostids=list(by_host), filter={"key_": [KEY_ACTIVITY, KEY_EVENTS, KEY_USB]})
        act = [it for it in items if it.get("key_") == KEY_ACTIVITY and str(it.get("hostid")) in by_host]
        evs = [it for it in items if it.get("key_") in (KEY_EVENTS, KEY_USB) and str(it.get("hostid")) in by_host]
        dev_of = {str(it["itemid"]): by_host[str(it["hostid"])] for it in act + evs}

        # Work hours / app usage: the newest value per device and day wins.
        latest: dict[tuple[int, date], list[dict[str, Any]]] = {}
        if state.activity_since is None:
            values = [(it["itemid"], _clock(it), it.get("lastvalue")) for it in act]
        else:
            since = state.activity_since - HISTORY_OVERLAP
            fresh = [str(it["itemid"]) for it in act if _clock(it) >= since]
            rows = client.history_get(fresh, VALUE_TYPE_TEXT, since, now_ts) if fresh else []
            values = [(r.get("itemid"), int(r.get("clock") or 0), r.get("value")) for r in rows]
        for itemid, _clk, value in sorted(values, key=lambda v: v[1]):
            parsed = parse_activity(value)
            dev = dev_of.get(str(itemid))
            if parsed is None or dev is None:
                continue
            latest[(dev.id, parsed[0])] = parsed[1]
        for (device_id, day), users in latest.items():
            res.activity_users += store_activity(db, device_id, day, users, now)
        db.flush()
        state.activity_since = now_ts

        # Events: every value since the previous run (each holds only new events).
        since = (state.events_since if state.events_since is not None else now_ts - EVENTS_FIRST_LOOKBACK) - (
            HISTORY_OVERLAP
        )
        fresh = [str(it["itemid"]) for it in evs if _clock(it) >= since]
        rows = client.history_get(fresh, VALUE_TYPE_TEXT, since, now_ts) if fresh else []
        # One store per device (the session does not autoflush: two values with the same key must meet here).
        per_device: dict[int, dict[str, dict[str, Any]]] = {}
        for r in sorted(rows, key=lambda x: int(x.get("clock") or 0)):
            dev = dev_of.get(str(r.get("itemid")))
            if dev is not None:
                for e in parse_events(r.get("value")):
                    per_device.setdefault(dev.id, {}).setdefault(e["key"], e)
        for device_id, by_key in per_device.items():
            res.events_added += store_events(db, device_id, list(by_key.values()), now)
        db.flush()
        state.events_since = now_ts
    res.admin_changes = diff_admins(db, now)
    db.commit()
    return res


async def pc_data_loop(
    factory: sessionmaker[Session], provider: Provider, settings: Settings, stop: asyncio.Event
) -> None:
    """Every LOOP_SECONDS (zabbix mode): orbit.activity + orbit.events into Orbit's tables and the local admin
    comparison; once a day the clean-up. Never raises: a failed run is logged and tried again next time."""
    from .providers.zabbix import ZabbixError, ZabbixProvider

    zbx = provider if isinstance(provider, ZabbixProvider) else None
    state = PcDataState()
    next_prune = 0.0

    def once() -> None:
        with factory() as db:
            if zbx is not None:
                r = run_zabbix_pc_data(db, zbx.client, state)
            else:
                r = PcDataResult(admin_changes=diff_admins(db))
                db.commit()
            if r.activity_users or r.events_added or r.admin_changes:
                log.info(
                    "pc data: %s devices, %s user-days, %s new events, %s admin changes",
                    r.devices,
                    r.activity_users,
                    r.events_added,
                    r.admin_changes,
                )

    def prune_once() -> None:
        with factory() as db:
            prune(db)

    while not stop.is_set():
        jobs: list[tuple[str, Any]] = [("pc data", once)]
        if time.monotonic() >= next_prune:
            next_prune = time.monotonic() + 24 * 3600
            jobs.append(("pc data clean-up", prune_once))
        for name, fn in jobs:
            try:
                await asyncio.to_thread(fn)
            except ZabbixError as exc:
                log.warning("%s failed: %s", name, exc)
            except Exception:
                log.exception("%s crashed", name)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=LOOP_SECONDS)


# ---- Reading (routers/pc_data.py) ------------------------------------------------------------------------------------


def _min(a: datetime | None, b: datetime | None) -> datetime | None:
    return b if a is None else a if b is None else min(a, b)


def _max(a: datetime | None, b: datetime | None) -> datetime | None:
    return b if a is None else a if b is None else max(a, b)


def activity_view(
    db: Session,
    device: Device,
    days: int,
    *,
    work_hours: bool,
    app_usage: bool,
    now: datetime | None = None,
    apps_per_user: int = 10,
) -> dict[str, Any]:
    """Work hours and app usage of one device for the last `days` IST days (today first, every day listed).

    The rule for personal data: per-user work hours (first / last activity, active / idle) need reports.work_hours,
    per-user app lists need reports.app_usage. Without either, a day has only its totals (no user names)."""
    now = now or utcnow()
    today = ist_today(now)
    first_day = today - timedelta(days=days - 1)
    rows = db.scalars(
        select(UserActivityDay).where(
            UserActivityDay.device_id == device.id, UserActivityDay.day >= first_day, UserActivityDay.day <= today
        )
    ).all()
    app_rows = (
        db.scalars(
            select(AppUsageDay).where(
                AppUsageDay.device_id == device.id, AppUsageDay.day >= first_day, AppUsageDay.day <= today
            )
        ).all()
        if app_usage
        else []
    )
    apps_by: dict[tuple[date, str], list[AppUsageDay]] = {}
    for a in app_rows:
        apps_by.setdefault((a.day, a.username.lower()), []).append(a)
    by_day: dict[date, list[UserActivityDay]] = {}
    for r in rows:
        by_day.setdefault(r.day, []).append(r)

    out_days = []
    for i in range(days):
        day = today - timedelta(days=i)
        users = sorted(by_day.get(day, []), key=lambda r: (-r.active_seconds, r.username.lower()))
        totals: dict[str, Any] = {
            "users": len(users),
            "first_active_at": None,
            "last_active_at": None,
            "active_seconds": 0,
            "idle_seconds": 0,
        }
        for u in users:
            totals["first_active_at"] = _min(totals["first_active_at"], u.first_active_at)
            totals["last_active_at"] = _max(totals["last_active_at"], u.last_active_at)
            totals["active_seconds"] += u.active_seconds
            totals["idle_seconds"] += u.idle_seconds
        users_out = []
        if work_hours or app_usage:
            for u in users:
                apps = sorted(apps_by.get((day, u.username.lower()), []), key=lambda a: (-a.seconds, a.app))
                users_out.append(
                    {
                        "username": u.username,
                        "first_active_at": u.first_active_at if work_hours else None,
                        "last_active_at": u.last_active_at if work_hours else None,
                        "active_seconds": u.active_seconds if work_hours else None,
                        "idle_seconds": u.idle_seconds if work_hours else None,
                        "apps": [
                            {"app": a.app, "title": a.app_title, "seconds": a.seconds}
                            for a in apps[:apps_per_user]
                            if a.seconds > 0
                        ],
                    }
                )
        out_days.append({"day": day, "totals": totals, "users": users_out})

    has_any = db.scalar(select(UserActivityDay.id).where(UserActivityDay.device_id == device.id).limit(1)) is not None
    return {
        "device_id": device.id,
        "work_hours": work_hours,
        "app_usage": app_usage,
        "needs_agent": not has_any and not is_linux(device) and not agent_at_least(agent_version_for(db, device)),
        "last_update": db.scalar(
            select(func.max(UserActivityDay.updated_at)).where(UserActivityDay.device_id == device.id)
        ),
        "days": out_days,
    }


def event_list(
    db: Session,
    device: Device,
    kinds: list[str] | None,
    limit: int,
    offset: int,
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict[str, Any]:
    """A device's events, newest first, optionally only some kinds and a time range (the PDF export's dates);
    `counts` = all its events per kind."""
    q = select(DeviceEvent).where(DeviceEvent.device_id == device.id)
    tq = select(func.count(DeviceEvent.id)).where(DeviceEvent.device_id == device.id)
    if kinds:
        q = q.where(DeviceEvent.kind.in_(kinds))
        tq = tq.where(DeviceEvent.kind.in_(kinds))
    if since is not None:
        q = q.where(DeviceEvent.at >= since)
        tq = tq.where(DeviceEvent.at >= since)
    if until is not None:
        q = q.where(DeviceEvent.at <= until)
        tq = tq.where(DeviceEvent.at <= until)
    items = db.scalars(q.order_by(DeviceEvent.at.desc(), DeviceEvent.id.desc()).offset(offset).limit(limit)).all()
    counts = {k: 0 for k in EVENT_KINDS}
    for kind, n in db.execute(
        select(DeviceEvent.kind, func.count(DeviceEvent.id))
        .where(DeviceEvent.device_id == device.id)
        .group_by(DeviceEvent.kind)
    ).tuples():
        if kind in counts:
            counts[kind] = int(n)
    return {
        "items": [{"id": e.id, "at": e.at, "kind": e.kind, "title": e.title, "detail": e.detail or {}} for e in items],
        "total": int(db.scalar(tq) or 0),
        "counts": counts,
        "needs_agent": sum(counts.values()) == 0
        and not is_linux(device)
        and not agent_at_least(agent_version_for(db, device)),
    }
