"""Reports (Phase 2b steps F and I): work hours, app usage and the compliance report, as JSON for the dashboard and as
Excel files (openpyxl).

Data
- Work hours and app usage come from agent 0.2.4's orbit.activity item (tables user_activity_days and app_usage_days):
  per device, IST day and Windows user. "Active" = keyboard or mouse used within the last 5 minutes (the Orbit session
  helper measures it); "idle" = signed in without input for longer. Devices with an older agent have no rows.
- The compliance report comes from the cached inventory (Device.hardware / os / security / open_ports / ips), the
  login history (logon_events) and the same rules as the Security page (risk.py).

Rights and scope (routers/reports.py, routers/compliance.py): reports.work_hours, reports.app_usage and
reports.compliance (one switch each: personal and sensitive data), and only the devices in the user's see-scope (super
admins: everything). Every Excel download is audited.

Excel: strings are always written as text (a value such as "=cmd" never becomes a formula), characters Excel can't
store are dropped, times are India time, the header row is frozen and has a filter.
"""

from __future__ import annotations

import io
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import func, not_, select
from sqlalchemy.orm import Session

from . import risk
from .db import LIKE_ESCAPE, contains_pattern
from .errors import ApiError
from .logons import password_check_expr, visible_conditions
from .market_hours import IST
from .models import AppUsageDay, Branch, Device, LogonEvent, Room, User, UserActivityDay
from .scope import Scope
from .timeutil import as_utc, parse_ts
from .views import activation_raw, device_list_query, device_query, hosting_server_ids, risk_device_type

MAX_RANGE_DAYS = 366
MAX_JSON_ROWS = 5000  # daily rows sent to the page; the Excel file has all of them
TOP_APPS = 100  # apps listed on the page
USER_TOP_APPS = 5  # apps listed per user on the page
LOGIN_DAYS = 30  # the compliance report's login window
NOT_REPORTING_HOURS = 24  # an agent device silent this long counts as "not reporting"
ACTIVE_NOTE = "Active = keyboard or mouse used within 5 minutes; needs agent 0.2.4"
ACTIVE_WINDOW = 5 * 60  # seconds after the last input that still count as active


# ---- filters -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ReportFilter:
    start: date
    end: date
    branch_id: int | None = None
    room_id: int | None = None
    username: str | None = None
    device_id: int | None = None

    def as_dict(self) -> dict[str, Any]:
        """For the audit log and the Excel header."""
        out: dict[str, Any] = {"from": self.start.isoformat(), "to": self.end.isoformat()}
        for k in ("branch_id", "room_id", "username", "device_id"):
            v = getattr(self, k)
            if v not in (None, ""):
                out[k] = v
        return out


def ist_today(now: datetime) -> date:
    return as_utc(now).astimezone(IST).date()


def _parse_day(value: str | None, name: str) -> date | None:
    if value is None or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError as exc:
        raise ApiError(422, "validation_error", f"{name}: use a date like 2026-09-30") from exc


def parse_filter(
    now: datetime,
    from_: str | None,
    to: str | None,
    branch_id: int | None = None,
    room_id: int | None = None,
    username: str | None = None,
    device_id: int | None = None,
) -> ReportFilter:
    """From / to are IST days (YYYY-MM-DD), both included. Default: today. At most MAX_RANGE_DAYS days."""
    today = ist_today(now)
    start = _parse_day(from_, "from")
    end = _parse_day(to, "to")
    if start is None and end is None:
        start = end = today
    elif start is None:
        start = end
    elif end is None:
        end = today if start <= today else start
    assert start is not None and end is not None
    if end < start:
        raise ApiError(422, "validation_error", "to: the end date is before the start date")
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise ApiError(422, "validation_error", f"Pick at most {MAX_RANGE_DAYS} days")
    user = (username or "").strip() or None
    if user is not None and len(user) > 128:
        raise ApiError(422, "validation_error", "username: at most 128 characters")
    return ReportFilter(start, end, branch_id, room_id, user, device_id)


def device_conditions(scope: Scope, f: ReportFilter | None = None) -> list[Any]:
    """SQL conditions on Device: the user's MANAGE scope plus the branch / room / device filters. Work hours, app usage
    and logins are personal data: a head-office RDP server that only serves the user's branch also carries other
    branches' users, so seeing that server (the see-scope) is not enough (security review B5)."""
    conds: list[Any] = []
    filt = scope.manage_filter()
    if filt is not None:
        conds.append(filt)
    if f is not None:
        if f.branch_id is not None:
            conds.append(Device.room_id.in_(select(Room.id).where(Room.branch_id == f.branch_id)))
        if f.room_id is not None:
            conds.append(Device.room_id == f.room_id)
        if f.device_id is not None:
            conds.append(Device.id == f.device_id)
    return conds


def _devices_by_id(db: Session, ids: Iterable[int]) -> dict[int, Device]:
    wanted = sorted(set(ids))
    out: dict[int, Device] = {}
    for i in range(0, len(wanted), 500):
        for d in db.scalars(device_list_query().where(Device.id.in_(wanted[i : i + 500]))).unique():
            out[d.id] = d
    return out


def _place(d: Device | None) -> tuple[str | None, str | None]:
    room = d.room if d is not None else None
    return (room.branch.name if room is not None else None), (room.name if room is not None else None)


def ist(value: datetime | None) -> datetime | None:
    return as_utc(value).astimezone(IST) if value is not None else None


def _minute_of_day(value: datetime | None) -> int | None:
    t = ist(value)
    return t.hour * 60 + t.minute if t is not None else None


def hhmm(minutes: float | None) -> str | None:
    if minutes is None:
        return None
    m = round(minutes)
    return f"{m // 60 % 24:02d}:{m % 60:02d}"


# ---- work hours ----------------------------------------------------------------------------------------------------


@dataclass
class WorkRow:
    day: date
    username: str
    device_id: int
    hostname: str
    alias: str | None
    branch_name: str | None
    room_name: str | None
    first_active_at: datetime | None
    last_active_at: datetime | None
    active_seconds: int
    idle_seconds: int


@dataclass
class UserSummary:
    username: str
    days_present: int
    pcs: list[str]
    first_day: date | None
    last_day: date | None
    avg_start: str | None  # "09:12" IST
    avg_end: str | None
    active_seconds: int
    idle_seconds: int

    @property
    def avg_active_seconds(self) -> int:
        return self.active_seconds // self.days_present if self.days_present else 0


def work_rows(db: Session, scope: Scope, f: ReportFilter) -> list[WorkRow]:
    """One row per device, IST day and user in the range, newest day first."""
    a = UserActivityDay
    # Plain columns, not ORM objects: a month of the whole office is thousands of rows.
    q = (
        select(a.day, a.username, a.device_id, a.first_active_at, a.last_active_at, a.active_seconds, a.idle_seconds)
        .join(Device, Device.id == a.device_id)
        .where(a.day >= f.start, a.day <= f.end, *device_conditions(scope, f))
    )
    if f.username:
        q = q.where(func.lower(a.username).like(contains_pattern(f.username), escape=LIKE_ESCAPE))
    rows = db.execute(q).tuples().all()
    devices = _devices_by_id(db, (r[2] for r in rows))
    out: list[WorkRow] = []
    for day, username, device_id, first_at, last_at, active, idle in rows:
        d = devices.get(device_id)
        branch, room = _place(d)
        out.append(
            WorkRow(
                day=day,
                username=username,
                device_id=device_id,
                hostname=d.hostname if d is not None else f"#{device_id}",
                alias=d.alias if d is not None else None,
                branch_name=branch,
                room_name=room,
                first_active_at=first_at,
                last_active_at=last_at,
                active_seconds=max(0, int(active or 0)),
                idle_seconds=max(0, int(idle or 0)),
            )
        )
    out.sort(key=lambda w: (-w.day.toordinal(), w.username.lower(), w.hostname.lower()))
    return out


def _day_totals(day: dict[str, Any]) -> tuple[int, int]:
    """(active, idle) seconds of one user's day over all their PCs. Time on two PCs at once (e.g. a PC and the RDP
    server it is connected to both see the same keyboard) is counted once: the day's active time is at most its span
    (first to last activity, plus the last 5-minute window), and idle time fills at most the rest."""
    active, idle = int(day["active"]), int(day["idle"])
    if day["first"] is None or day["last"] is None:
        return active, idle
    span = max(0, int((as_utc(day["last"]) - as_utc(day["first"])).total_seconds())) + ACTIVE_WINDOW
    active = min(active, span)
    return active, min(idle, max(0, span - active))


def work_summary(rows: Sequence[WorkRow]) -> list[UserSummary]:
    """Per user (any case) over the range. A day counts as present when the user was active that day; a day on two
    PCs counts once (its start is the earliest, its end the latest of the PCs; its time see _day_totals)."""
    days: dict[str, dict[date, dict[str, Any]]] = defaultdict(dict)
    names: dict[str, str] = {}
    pcs: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        key = r.username.lower()
        names.setdefault(key, r.username)
        pcs[key].add(r.hostname)
        day = days[key].setdefault(r.day, {"first": None, "last": None, "active": 0, "idle": 0})
        if r.first_active_at is not None and (day["first"] is None or r.first_active_at < day["first"]):
            day["first"] = r.first_active_at
        if r.last_active_at is not None and (day["last"] is None or r.last_active_at > day["last"]):
            day["last"] = r.last_active_at
        day["active"] += r.active_seconds
        day["idle"] += r.idle_seconds
    out: list[UserSummary] = []
    for key, per_day in days.items():
        present = [d for d, v in per_day.items() if v["active"] > 0 or v["first"] is not None]
        starts = [m for d in present if (m := _minute_of_day(per_day[d]["first"])) is not None]
        ends = [m for d in present if (m := _minute_of_day(per_day[d]["last"])) is not None]
        totals = [_day_totals(v) for v in per_day.values()]
        out.append(
            UserSummary(
                username=names[key],
                days_present=len(present),
                pcs=sorted(pcs[key], key=str.lower),
                first_day=min(present) if present else None,
                last_day=max(present) if present else None,
                avg_start=hhmm(sum(starts) / len(starts)) if starts else None,
                avg_end=hhmm(sum(ends) / len(ends)) if ends else None,
                active_seconds=sum(a for a, _ in totals),
                idle_seconds=sum(i for _, i in totals),
            )
        )
    out.sort(key=lambda s: (-s.active_seconds, s.username.lower()))
    return out


# ---- app usage -----------------------------------------------------------------------------------------------------


@dataclass
class AppRow:
    day: date
    username: str
    device_id: int
    hostname: str
    branch_name: str | None
    room_name: str | None
    app: str
    title: str | None
    seconds: int


@dataclass
class AppTotal:
    app: str
    title: str | None
    seconds: int
    users: int
    pcs: int


@dataclass
class UserApps:
    username: str
    seconds: int
    apps: list[tuple[str, str | None, int]]  # (app, title, seconds), biggest first (all of them)


def app_rows(db: Session, scope: Scope, f: ReportFilter) -> list[AppRow]:
    u = AppUsageDay
    # Plain columns, not ORM objects: a month of the whole office is tens of thousands of rows.
    q = (
        select(u.day, u.username, u.device_id, u.app, u.app_title, u.seconds)
        .join(Device, Device.id == u.device_id)
        .where(u.day >= f.start, u.day <= f.end, *device_conditions(scope, f))
    )
    if f.username:
        q = q.where(func.lower(u.username).like(contains_pattern(f.username), escape=LIKE_ESCAPE))
    rows = db.execute(q).tuples().all()
    devices = _devices_by_id(db, (r[2] for r in rows))
    places = {i: _place(d) for i, d in devices.items()}
    out: list[AppRow] = []
    for day, username, device_id, app, title, seconds in rows:
        d = devices.get(device_id)
        branch, room = places.get(device_id, (None, None))
        out.append(
            AppRow(
                day=day,
                username=username,
                device_id=device_id,
                hostname=d.hostname if d is not None else f"#{device_id}",
                branch_name=branch,
                room_name=room,
                app=(app or "").strip() or "unknown",
                title=(title or "").strip() or None,
                seconds=max(0, int(seconds or 0)),
            )
        )
    out.sort(key=lambda a: (-a.day.toordinal(), a.username.lower(), a.hostname.lower(), -a.seconds))
    return out


def _app_key(app: str) -> str:
    return app.lower().removesuffix(".exe")


class _AppNames:
    """The name to show per app key: the spelling (without ".exe") and the product name seen for the most time."""

    def __init__(self) -> None:
        self.spellings: dict[str, Counter[str]] = defaultdict(Counter)
        self.titles: dict[str, Counter[str]] = defaultdict(Counter)

    def add(self, r: AppRow) -> str:
        k = _app_key(r.app)
        self.spellings[k][r.app[:-4] if r.app.lower().endswith(".exe") else r.app] += r.seconds + 1
        if r.title:
            self.titles[k][r.title] += r.seconds + 1
        return k

    def app(self, k: str) -> str:
        return self.spellings[k].most_common(1)[0][0]

    def title(self, k: str) -> str | None:
        return self.titles[k].most_common(1)[0][0] if self.titles[k] else None


def app_totals(rows: Sequence[AppRow]) -> list[AppTotal]:
    """Per app (process name, any case, ".exe" or not): time, users and PCs; biggest first."""
    seconds: Counter[str] = Counter()
    users: dict[str, set[str]] = defaultdict(set)
    pcs: dict[str, set[int]] = defaultdict(set)
    names = _AppNames()
    for r in rows:
        k = names.add(r)
        seconds[k] += r.seconds
        users[k].add(r.username.lower())
        pcs[k].add(r.device_id)
    out = [
        AppTotal(app=names.app(k), title=names.title(k), seconds=s, users=len(users[k]), pcs=len(pcs[k]))
        for k, s in seconds.items()
    ]
    out.sort(key=lambda a: (-a.seconds, a.app.lower()))
    return out


def user_apps(rows: Sequence[AppRow]) -> list[UserApps]:
    """Per user (any case): total foreground time and every app, biggest first."""
    per: dict[str, Counter[str]] = defaultdict(Counter)
    users: dict[str, str] = {}
    names = _AppNames()
    for r in rows:
        u = r.username.lower()
        users.setdefault(u, r.username)
        per[u][names.add(r)] += r.seconds
    out = []
    for u, apps in per.items():
        ordered = sorted(apps.items(), key=lambda kv: (-kv[1], kv[0]))
        out.append(
            UserApps(
                username=users[u],
                seconds=sum(apps.values()),
                apps=[(names.app(k), names.title(k), s) for k, s in ordered],
            )
        )
    out.sort(key=lambda x: (-x.seconds, x.username.lower()))
    return out


# ---- compliance ----------------------------------------------------------------------------------------------------


def compliance_devices(db: Session, scope: Scope) -> list[Device]:
    """The devices the compliance report covers: approved PCs and servers with the Orbit agent (the Security page's
    set), in the user's manage scope (the report holds logins and admin accounts: personal data, B5), by branch,
    room and name."""
    q = device_query().where(
        Device.state == "approved",
        Device.type.in_(risk.AGENT_TYPES),
        Device.discovered_by.notin_(("rdp", "scan", "manual")),
    )
    filt = scope.manage_filter()
    if filt is not None:
        q = q.where(filt)
    devices = list(db.scalars(q).unique())

    def key(d: Device) -> tuple[int, str, str, str]:
        if d.room is None:
            return (1, "", "", d.hostname.lower())
        return (0, d.room.branch.name.lower(), d.room.name.lower(), d.hostname.lower())

    return sorted(devices, key=key)


def scope_label(db: Session, scope: Scope) -> str:
    """ "All branches", or the branches and rooms the user covers ("Branch 1; Head office → Dealing room")."""
    if scope.all:
        return "All branches"
    parts = [b.name for b in db.scalars(select(Branch).where(Branch.id.in_(scope.branch_ids)).order_by(Branch.name))]
    for r in db.scalars(select(Room).where(Room.id.in_(scope.room_ids))):
        if r.branch_id not in scope.branch_ids:
            parts.append(f"{r.branch.name} → {r.name}")
    return "; ".join(parts) if parts else "No branches"


def _num(value: Any) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _text(value: Any, limit: int = 160) -> str | None:
    t = str(value or "").replace("\x00", "").strip()
    return t[:limit] or None


def updates_state(security: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Windows Update with the Security page's rule: overdue = 10+ pending, or the last install over 30 days ago."""
    wu = security.get("windows_update") if isinstance(security.get("windows_update"), dict) else None
    pending = wu.get("pending_count") if wu else None
    last = parse_ts(wu.get("last_installed_at")) if wu and isinstance(wu.get("last_installed_at"), str) else None
    if not isinstance(pending, int) or isinstance(pending, bool):
        state = "unknown"
        pending = None
    elif pending == 0:
        state = "up_to_date"
    else:
        old = last is not None and (now - last).days > risk.UPDATES_CRITICAL_DAYS
        state = "overdue" if pending >= risk.UPDATES_CRITICAL_COUNT or old else "pending"
    return {"pending": pending, "last_installed_at": last, "state": state}


@dataclass
class LoginCounts:
    logins: int = 0
    failed: int = 0
    last_login_at: datetime | None = None
    users: set[str] | None = None


def login_rows(db: Session, device_ids: list[int], since: datetime) -> list[tuple[int, str, str, int, datetime]]:
    """(device id, username, event, count, last at) for logons and failed logons since `since`: the same rows as the
    Login history page (duplicates, reconnect checks and password checks left out)."""
    if not device_ids:
        return []
    out: list[tuple[int, str, str, int, datetime]] = []
    for i in range(0, len(device_ids), 500):
        conds = [
            LogonEvent.device_id.in_(device_ids[i : i + 500]),
            LogonEvent.at >= since,
            LogonEvent.event.in_(("logon", "failed")),
        ]
        q = (
            select(LogonEvent.device_id, LogonEvent.username, LogonEvent.event, func.count(), func.max(LogonEvent.at))
            .where(*conds, *visible_conditions(db), not_(password_check_expr(db)))
            .group_by(LogonEvent.device_id, LogonEvent.username, LogonEvent.event)
        )
        for device_id, username, event, n, last in db.execute(q):
            out.append((int(device_id), str(username), str(event), int(n), as_utc(last)))
    return out


def compliance_data(db: Session, scope: Scope, user: User, now: datetime) -> dict[str, Any]:
    """Everything the compliance page and its Excel file show: per device facts and the summary counts."""
    devices = compliance_devices(db, scope)
    hosting = hosting_server_ids(db, [d.id for d in devices])
    since = now - timedelta(days=LOGIN_DAYS)
    logins: dict[int, LoginCounts] = defaultdict(lambda: LoginCounts(users=set()))
    by_user: dict[tuple[int, str], dict[str, Any]] = {}
    for device_id, username, event, n, last in login_rows(db, [d.id for d in devices], since):
        c = logins[device_id]
        row = by_user.setdefault(
            (device_id, username.lower()),
            {"device_id": device_id, "username": username, "logins": 0, "failed": 0, "last_login_at": None},
        )
        if event == "logon":
            c.logins += n
            row["logins"] += n
            assert c.users is not None
            c.users.add(username.lower())
            if c.last_login_at is None or last > c.last_login_at:
                c.last_login_at = last
            if row["last_login_at"] is None or last > row["last_login_at"]:
                row["last_login_at"] = last
        else:
            c.failed += n
            row["failed"] += n

    items: list[dict[str, Any]] = []
    stale_after = now - timedelta(hours=NOT_REPORTING_HOURS)
    for d in devices:
        sec = d.security if isinstance(d.security, dict) else {}
        hw = d.hardware if isinstance(d.hardware, dict) else {}
        os_ = d.os if isinstance(d.os, dict) else {}
        branch, room = _place(d)
        disks = [x for x in hw.get("disks") or [] if isinstance(x, dict) and _num(x.get("size_gb"))]
        lock_state, lock_minutes = risk.screen_lock(sec)
        fw_state, fw_off = risk.firewall_state(sec)
        fw = sec.get("firewall") if isinstance(sec.get("firewall"), dict) else {}
        admins = risk.local_admins(sec)
        av = sec.get("antivirus") if isinstance(sec.get("antivirus"), dict) else None
        act = activation_raw(d)
        rtype = risk_device_type(d, hosting)
        ports = [p for p in d.open_ports or [] if isinstance(p, dict)]
        risky = [
            {
                "port": r["port"],
                "name": r["name"],
                "severity": r["severity"],
                "protos": r["protos"],
                "process": r["process"],
            }
            for r in risk.risky_services(ports, rtype)
            if r["severity"] != "info"
        ]
        lc = logins.get(d.id) or LoginCounts(users=set())
        seen = as_utc(d.last_seen_at) if d.last_seen_at is not None else None
        items.append(
            {
                "id": d.id,
                "hostname": d.hostname,
                "alias": d.alias,
                "type": d.type,
                "branch_name": branch,
                "room_name": room,
                "assigned_user": d.assigned_user,
                "department": d.department,
                "asset_tag": d.asset_tag,
                "serial": d.serial,
                "manufacturer": _text(hw.get("manufacturer")),
                "model": _text(hw.get("model")),
                "cpu": _text(hw.get("cpu")),
                "ram_gb": _num(hw.get("ram_gb")),
                "disk_gb": round(sum(float(x["size_gb"]) for x in disks), 1) if disks else None,
                "os_name": _text(os_.get("name")),
                "os_build": _text(os_.get("build"), 40),
                "ips": [str(ip.get("ip")) for ip in d.ips or [] if isinstance(ip, dict) and ip.get("ip")],
                "last_seen_at": seen,
                "reporting": seen is not None and seen >= stale_after,
                "agent_version": d.agent_version,
                "updates": updates_state(sec, now),
                "antivirus": {
                    "state": risk.antivirus_state(d.security),
                    "name": _text(av.get("name")) if av else None,
                },
                "encryption": {"state": risk.encryption_state(sec), "volumes": risk.encryption_volumes(sec)},
                "local_admins": {
                    "state": risk.admins_state(sec),
                    "count": len(admins) if admins is not None else None,
                    "members": admins or [],
                },
                "screen_lock": {"state": lock_state, "minutes": lock_minutes},
                "firewall": {
                    "state": fw_state,
                    "off_profiles": fw_off,
                    "profiles": {p: fw.get(p) if isinstance(fw.get(p), bool) else None for p in risk.FIREWALL_PROFILES},
                },
                "activation": risk.activation_group(act.get("status") if act else None),
                "risky_ports": risky,
                "logins": lc.logins,
                "failed_logins": lc.failed,
                "login_users": len(lc.users or ()),
                "last_login_at": lc.last_login_at,
            }
        )

    host_of = {d.id: d.hostname for d in devices}
    for row in by_user.values():
        row["hostname"] = host_of.get(row["device_id"], f"#{row['device_id']}")
    login_table = sorted(by_user.values(), key=lambda r: (-r["failed"], -r["logins"], r["hostname"].lower()))
    return {
        "as_of": now,
        "generated_by": (user.full_name or user.username),
        "scope": scope_label(db, scope),
        "login_days": LOGIN_DAYS,
        "not_reporting_hours": NOT_REPORTING_HOURS,
        "max_local_admins": risk.MAX_LOCAL_ADMINS,
        "screen_lock_max_minutes": risk.SCREEN_LOCK_MAX_MINUTES,
        "devices": items,
        "logins": login_table,
        "summary": compliance_summary(items),
    }


def compliance_summary(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    def count(path: str, values: Iterable[str]) -> dict[str, int]:
        out = dict.fromkeys(values, 0)
        for it in items:
            v = it[path]["state"] if isinstance(it[path], dict) else it[path]
            out[v] = out.get(v, 0) + 1
        return out

    by_type = Counter(it["type"] for it in items)
    os_names = Counter(it["os_name"] or "Not reported" for it in items)
    enc = count("encryption", ("on", "off", "unknown", "not_reported"))
    lock = count("screen_lock", ("ok", "off", "long", "unknown", "not_reported"))
    return {
        "devices": len(items),
        "by_type": dict(sorted(by_type.items())),
        "os": [{"name": n, "count": c} for n, c in sorted(os_names.items(), key=lambda kv: (-kv[1], kv[0]))],
        "not_reporting": sum(1 for it in items if not it["reporting"]),
        "updates": count("updates", ("up_to_date", "pending", "overdue", "unknown")),
        "antivirus": count("antivirus", ("ok", "off", "outdated", "none", "not_reported")),
        "encryption": enc,
        "local_admins": count("local_admins", ("ok", "too_many", "unknown", "not_reported")),
        "screen_lock": lock,
        "firewall": count("firewall", ("on", "off", "unknown", "not_reported")),
        "activation": count("activation", ("licensed", "not_licensed", "unknown")),
        "logins": sum(it["logins"] for it in items),
        "failed_logins": sum(it["failed_logins"] for it in items),
        "risky_port_devices": sum(1 for it in items if it["risky_ports"]),
        "risky_port_critical": sum(1 for it in items if any(p["severity"] == "critical" for p in it["risky_ports"])),
    }


# ---- Excel ---------------------------------------------------------------------------------------------------------

HEADER_FONT = Font(bold=True)
HEADER_FILL = PatternFill("solid", fgColor="EEF1F5")  # the dashboard's surface-2
TITLE_FONT = Font(bold=True, size=14)
DATE_FMT = "dd-mmm-yyyy"
TIME_FMT = "hh:mm"
DATETIME_FMT = "dd-mmm-yyyy hh:mm"
HOURS_FMT = "0.00"


@dataclass(frozen=True)
class Col:
    header: str
    width: int | None = None  # characters; None = fit the content (12..48)
    fmt: str | None = None


def _clean(value: Any) -> Any:
    """A value openpyxl can store: IST-naive datetimes, text without control characters."""
    if isinstance(value, datetime):
        return as_utc(value).astimezone(IST).replace(tzinfo=None)
    if isinstance(value, str):
        return ILLEGAL_CHARACTERS_RE.sub("", value)
    if isinstance(value, (list, tuple, set)):
        return ", ".join(str(v) for v in value)
    return value


def write_sheet(ws: Worksheet, cols: Sequence[Col], rows: Iterable[Sequence[Any]], start_row: int = 1) -> None:
    """A table: bold header on `start_row`, frozen, with a filter; strings stay text, never formulas."""
    for c, col in enumerate(cols, start=1):
        cell = ws.cell(row=start_row, column=c, value=col.header)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical="center")
    widths = [len(col.header) for col in cols]
    n = start_row
    for row in rows:
        n += 1
        for c, (col, raw) in enumerate(zip(cols, row, strict=False), start=1):
            value = _clean(raw)
            cell = ws.cell(row=n, column=c)
            cell.value = value
            if isinstance(value, str):
                cell.data_type = "s"  # "=..." stays text
                widths[c - 1] = max(widths[c - 1], min(len(value), 60))
            elif value is not None:
                widths[c - 1] = max(widths[c - 1], 10)
            if col.fmt and value is not None and not isinstance(value, str):
                cell.number_format = col.fmt
    for c, col in enumerate(cols, start=1):
        ws.column_dimensions[get_column_letter(c)].width = col.width or max(12, min(48, widths[c - 1] + 2))
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    last = get_column_letter(len(cols))
    ws.auto_filter.ref = f"A{start_row}:{last}{max(n, start_row + 1)}"


def write_key_values(ws: Worksheet, title: str, pairs: Sequence[tuple[str, Any]]) -> None:
    ws.cell(row=1, column=1, value=_clean(title)).font = TITLE_FONT
    for i, (k, v) in enumerate(pairs, start=3):
        ws.cell(row=i, column=1, value=_clean(k)).font = HEADER_FONT
        cell = ws.cell(row=i, column=2)
        value = _clean(v)
        cell.value = value
        if isinstance(value, str):
            cell.data_type = "s"
        elif isinstance(value, datetime):
            cell.number_format = DATETIME_FMT
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 60


def workbook_bytes(wb: Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _hours(seconds: int | None) -> float | None:
    return round(seconds / 3600, 2) if seconds is not None else None


def filter_pairs(f: ReportFilter, extra: Sequence[tuple[str, Any]] = ()) -> list[tuple[str, Any]]:
    return [("From", f.start.isoformat()), ("To", f.end.isoformat()), *extra]


def work_hours_xlsx(rows: Sequence[WorkRow], summary: Sequence[UserSummary], meta: Sequence[tuple[str, Any]]) -> bytes:
    wb = Workbook()
    daily = wb.active
    assert daily is not None
    daily.title = "Daily"
    write_sheet(
        daily,
        [
            Col("Date", 13, DATE_FMT),
            Col("User"),
            Col("PC"),
            Col("PC name (alias)"),
            Col("Branch"),
            Col("Room"),
            Col("First activity (IST)", 20, TIME_FMT),
            Col("Last activity (IST)", 20, TIME_FMT),
            Col("Active hours", 13, HOURS_FMT),
            Col("Idle hours", 12, HOURS_FMT),
        ],
        (
            (
                r.day,
                r.username,
                r.hostname,
                r.alias,
                r.branch_name,
                r.room_name,
                r.first_active_at,
                r.last_active_at,
                _hours(r.active_seconds),
                _hours(r.idle_seconds),
            )
            for r in rows
        ),
    )
    ws = wb.create_sheet("Summary")
    write_sheet(
        ws,
        [
            Col("User"),
            Col("Days present", 14),
            Col("Average start (IST)", 20),
            Col("Average end (IST)", 20),
            Col("Active hours", 13, HOURS_FMT),
            Col("Idle hours", 12, HOURS_FMT),
            Col("Average active hours a day", 26, HOURS_FMT),
            Col("PCs"),
        ],
        (
            (
                s.username,
                s.days_present,
                s.avg_start,
                s.avg_end,
                _hours(s.active_seconds),
                _hours(s.idle_seconds),
                _hours(s.avg_active_seconds),
                s.pcs,
            )
            for s in summary
        ),
    )
    about = wb.create_sheet("About")
    write_key_values(about, "Orbit work hours report", [*meta, ("Note", ACTIVE_NOTE)])
    return workbook_bytes(wb)


def app_usage_xlsx(
    rows: Sequence[AppRow], totals: Sequence[AppTotal], users: Sequence[UserApps], meta: Sequence[tuple[str, Any]]
) -> bytes:
    wb = Workbook()
    top = wb.active
    assert top is not None
    top.title = "Top apps"
    grand = sum(t.seconds for t in totals) or 1
    write_sheet(
        top,
        [
            Col("App"),
            Col("Name"),
            Col("Hours", 10, HOURS_FMT),
            Col("Share %", 10, "0.0"),
            Col("Users", 8),
            Col("PCs", 8),
        ],
        ((t.app, t.title, _hours(t.seconds), round(t.seconds * 100 / grand, 1), t.users, t.pcs) for t in totals),
    )
    by_user = wb.create_sheet("By user")
    write_sheet(
        by_user,
        [
            Col("User"),
            Col("App"),
            Col("Name"),
            Col("Hours", 10, HOURS_FMT),
            Col("Share of the user's time %", 26, "0.0"),
        ],
        (
            (u.username, app, title, _hours(s), round(s * 100 / (u.seconds or 1), 1))
            for u in users
            for app, title, s in u.apps
        ),
    )
    daily = wb.create_sheet("Daily")
    write_sheet(
        daily,
        [
            Col("Date", 13, DATE_FMT),
            Col("User"),
            Col("PC"),
            Col("Branch"),
            Col("Room"),
            Col("App"),
            Col("Name"),
            Col("Minutes", 10, "0"),
        ],
        (
            (r.day, r.username, r.hostname, r.branch_name, r.room_name, r.app, r.title, round(r.seconds / 60))
            for r in rows
        ),
    )
    about = wb.create_sheet("About")
    write_key_values(
        about,
        "Orbit app usage report",
        [*meta, ("Note", "Time an app was in the foreground while the user was signed in; needs agent 0.2.4")],
    )
    return workbook_bytes(wb)


STATE_TEXT = {
    "updates": {"up_to_date": "Up to date", "pending": "Pending", "overdue": "Overdue", "unknown": "Not reported"},
    "antivirus": {
        "ok": "On and up to date",
        "off": "Off",
        "outdated": "Out of date",
        "none": "None found",
        "not_reported": "Not reported",
    },
    "encryption": {"on": "Encrypted", "off": "Not encrypted", "unknown": "Unknown", "not_reported": "Not reported"},
    "local_admins": {"ok": "OK", "too_many": "Too many", "unknown": "Could not read", "not_reported": "Not reported"},
    "screen_lock": {"ok": "OK", "off": "Off", "long": "Too long", "unknown": "Unknown", "not_reported": "Not reported"},
    "firewall": {"on": "On", "off": "Off", "unknown": "Unknown", "not_reported": "Not reported"},
    "activation": {"licensed": "Activated", "not_licensed": "Not activated", "unknown": "Not reported"},
}
TYPE_TEXT = {
    "pc": "PC",
    "server": "Server",
    "rdp_server": "RDP server",
    "shared_pc": "Shared PC",
    "rdp_client": "RDP-connected PC",
}


def _where(it: dict[str, Any]) -> str | None:
    if not it["branch_name"]:
        return None
    return f"{it['branch_name']} → {it['room_name']}" if it["room_name"] else it["branch_name"]


def _profile(v: bool | None) -> str:
    return "On" if v is True else "Off" if v is False else "Unknown"


def compliance_xlsx(data: dict[str, Any], firm_name: str) -> bytes:
    items: list[dict[str, Any]] = data["devices"]
    s = data["summary"]
    wb = Workbook()
    summary = wb.active
    assert summary is not None
    summary.title = "Summary"
    pairs: list[tuple[str, Any]] = [
        ("Firm", firm_name or None),
        ("Generated", data["as_of"]),
        ("Generated by", data["generated_by"]),
        ("Scope", data["scope"]),
        ("PCs and servers", s["devices"]),
        (f"Not reporting (silent over {data['not_reporting_hours']} h)", s["not_reporting"]),
        ("Windows updates: up to date", s["updates"]["up_to_date"]),
        ("Windows updates: pending", s["updates"]["pending"]),
        ("Windows updates: overdue (10+ or none in 30 days)", s["updates"]["overdue"]),
        ("Windows updates: not reported", s["updates"]["unknown"]),
        ("Antivirus on and up to date", s["antivirus"]["ok"]),
        ("Antivirus off", s["antivirus"]["off"]),
        ("Antivirus out of date", s["antivirus"]["outdated"]),
        ("Antivirus not reported", s["antivirus"]["none"] + s["antivirus"]["not_reported"]),
        ("Disk encrypted (BitLocker)", s["encryption"]["on"]),
        ("Disk not encrypted", s["encryption"]["off"]),
        ("Disk encryption unknown or not reported", s["encryption"]["unknown"] + s["encryption"]["not_reported"]),
        (f"More than {data['max_local_admins']} local admin accounts", s["local_admins"]["too_many"]),
        ("Screen lock off", s["screen_lock"]["off"]),
        (f"Screen lock later than {data['screen_lock_max_minutes']} minutes", s["screen_lock"]["long"]),
        ("Windows Firewall off (any profile)", s["firewall"]["off"]),
        ("Windows not activated", s["activation"]["not_licensed"]),
        (f"Logins in the last {data['login_days']} days", s["logins"]),
        (f"Failed logins in the last {data['login_days']} days", s["failed_logins"]),
        ("PCs and servers with risky open ports", s["risky_port_devices"]),
        ("Note", "Security status fields (encryption, screen lock, firewall, admins) need agent 0.2.4"),
    ]
    write_key_values(summary, f"{firm_name + ': ' if firm_name else ''}Orbit compliance report", pairs)

    def sheet(name: str, cols: list[Col], rows: Iterable[Sequence[Any]]) -> None:
        write_sheet(wb.create_sheet(name), cols, rows)

    sheet(
        "Assets",
        [
            Col("Name"),
            Col("Alias"),
            Col("Type", 16),
            Col("Branch → Room"),
            Col("User"),
            Col("Department"),
            Col("Asset tag"),
            Col("Serial"),
            Col("Make"),
            Col("Model"),
            Col("CPU"),
            Col("RAM GB", 9, "0"),
            Col("Disk GB", 9, "0"),
            Col("OS"),
            Col("OS build", 12),
            Col("IP addresses"),
            Col("Last seen (IST)", 18, DATETIME_FMT),
        ],
        (
            (
                it["hostname"],
                it["alias"],
                TYPE_TEXT.get(it["type"], it["type"]),
                _where(it),
                it["assigned_user"],
                it["department"],
                it["asset_tag"],
                it["serial"],
                it["manufacturer"],
                it["model"],
                it["cpu"],
                it["ram_gb"],
                it["disk_gb"],
                it["os_name"],
                it["os_build"],
                it["ips"],
                it["last_seen_at"],
            )
            for it in items
        ),
    )
    sheet(
        "Patches",
        [
            Col("Name"),
            Col("Branch → Room"),
            Col("OS"),
            Col("OS build", 12),
            Col("Status", 14),
            Col("Pending updates", 16, "0"),
            Col("Last update installed (IST)", 26, DATETIME_FMT),
        ],
        (
            (
                it["hostname"],
                _where(it),
                it["os_name"],
                it["os_build"],
                STATE_TEXT["updates"][it["updates"]["state"]],
                it["updates"]["pending"],
                it["updates"]["last_installed_at"],
            )
            for it in items
        ),
    )
    sheet(
        "Antivirus",
        [Col("Name"), Col("Branch → Room"), Col("Antivirus"), Col("Status", 20)],
        (
            (it["hostname"], _where(it), it["antivirus"]["name"], STATE_TEXT["antivirus"][it["antivirus"]["state"]])
            for it in items
        ),
    )
    sheet(
        "Encryption",
        [
            Col("Name"),
            Col("Branch → Room"),
            Col("System drive", 16),
            Col("Drive", 8),
            Col("BitLocker", 11),
            Col("Status"),
            Col("Method"),
        ],
        (
            row
            for it in items
            for row in (
                [
                    (
                        it["hostname"],
                        _where(it),
                        STATE_TEXT["encryption"][it["encryption"]["state"]],
                        v["drive"],
                        {"on": "On", "off": "Off"}.get(v["protection"], "Unknown"),
                        v["status"],
                        v["method"],
                    )
                    for v in it["encryption"]["volumes"]
                ]
                or [
                    (
                        it["hostname"],
                        _where(it),
                        STATE_TEXT["encryption"][it["encryption"]["state"]],
                        None,
                        None,
                        None,
                        None,
                    )
                ]
            )
        ),
    )
    sheet(
        "Local admins",
        [
            Col("Name"),
            Col("Branch → Room"),
            Col("Status", 14),
            Col("Admin accounts", 15, "0"),
            Col("Member"),
            Col("Kind", 8),
            Col("Source", 10),
        ],
        (
            row
            for it in items
            for row in (
                [
                    (
                        it["hostname"],
                        _where(it),
                        STATE_TEXT["local_admins"][it["local_admins"]["state"]],
                        it["local_admins"]["count"],
                        m["name"],
                        m["kind"],
                        m["source"],
                    )
                    for m in it["local_admins"]["members"]
                ]
                or [
                    (
                        it["hostname"],
                        _where(it),
                        STATE_TEXT["local_admins"][it["local_admins"]["state"]],
                        None,
                        None,
                        None,
                        None,
                    )
                ]
            )
        ),
    )
    sheet(
        "Screen lock + firewall",
        [
            Col("Name"),
            Col("Branch → Room"),
            Col("Screen lock", 13),
            Col("Locks after (minutes)", 21, "0"),
            Col("Firewall", 12),
            Col("Domain", 9),
            Col("Private", 9),
            Col("Public", 9),
        ],
        (
            (
                it["hostname"],
                _where(it),
                STATE_TEXT["screen_lock"][it["screen_lock"]["state"]],
                it["screen_lock"]["minutes"],
                STATE_TEXT["firewall"][it["firewall"]["state"]],
                _profile(it["firewall"]["profiles"]["domain"]),
                _profile(it["firewall"]["profiles"]["private"]),
                _profile(it["firewall"]["profiles"]["public"]),
            )
            for it in items
        ),
    )
    sheet(
        f"Logins ({data['login_days']} days)",
        [
            Col("Name"),
            Col("User"),
            Col("Logins", 9, "0"),
            Col("Failed logins", 14, "0"),
            Col("Last login (IST)", 18, DATETIME_FMT),
        ],
        ((r["hostname"], r["username"], r["logins"], r["failed"], r["last_login_at"]) for r in data["logins"]),
    )
    sheet(
        "Risky ports",
        [
            Col("Name"),
            Col("Branch → Room"),
            Col("Port", 8, "0"),
            Col("Protocol", 10),
            Col("Service"),
            Col("Program"),
            Col("Severity", 10),
        ],
        (
            (
                it["hostname"],
                _where(it),
                p["port"],
                "/".join(x.upper() for x in p["protos"]),
                p["name"],
                p["process"],
                p["severity"].title(),
            )
            for it in items
            for p in it["risky_ports"]
        ),
    )
    return workbook_bytes(wb)


def xlsx_name(kind: str, f: ReportFilter | None, now: datetime) -> str:
    if f is None:
        return f"orbit-{kind}-{ist_today(now).isoformat()}.xlsx"
    if f.start == f.end:
        return f"orbit-{kind}-{f.start.isoformat()}.xlsx"
    return f"orbit-{kind}-{f.start.isoformat()}-to-{f.end.isoformat()}.xlsx"


XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
