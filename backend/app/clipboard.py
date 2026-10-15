"""The copy-paste report (docs/clipboard-report.md): what was copied on the Windows PCs, by whom and from which app, and
which files were copied to USB drives.

Data path
- The Orbit tray app (agent/setup/src/Tray/ClipboardLog.cs, one per signed-in session, RDP sessions too) records each
  copy (Windows has no paste event: pastes can't be seen) and each burst of files written to a USB drive as one JSON
  line in C:\\ProgramData\\Orbit\\clip\\<session id>-<user SID>.jsonl. Metadata only: time, source app and window
  title, type (text | files | image | other), text length and SHA-256, file names and sizes, picture size. A text
  preview (the first 100 characters) only where the PC's restriction profile enforces clipboard_log = preview;
  clipboard_log = off records nothing. Password-manager copies are recorded as "excluded" (no content at all).
- The SYSTEM collector agent/collectors/clipboard.ps1 (Zabbix item orbit.clipboard, every minute) ships at most about
  200 complete lines per run, oldest first, with the user name taken from the SID in the file name (never from the
  line), then truncates what it has read.
- clipboard_loop (zabbix mode, every LOOP_SECONDS) reads the item history since its previous run and stores each record
  once per device (`key`). A preview is kept only when the device's clipboard_log is "preview" now (a record from a
  PC whose policy says otherwise loses it); a device whose clipboard_log is enforced "off" gets nothing stored (its
  tray may still send records: an older engine or a missing policy file, audit #30).
- Linux PCs (X11 sessions only): the agent's per-session recorder (agent/linux/clip/orbit_clip.py) hands each copy to
  the root live service over a local socket (the user name from the kernel's peer credentials, never from the line),
  which pushes the records (POST /api/agent/push "clipboard", the PC's update identity): store_pushed applies the same
  checks, level and dedupe. A Wayland session, where no program may watch another one's clipboard, is one row of kind
  "unsupported" (`format_name` "wayland").
- One user's bad line can't stop the report (audit #26): every number is clamped to its column, each device is stored
  in its own SAVEPOINT (a failing one is retried record by record, then skipped and logged), and the run's bookmark
  always moves on.
- Kept 90 days by default (app/retention.py, Settings > Data kept).

Reading (routers/clipboard.py): right reports.clipboard and the devices in the user's MANAGE scope (personal data, like
work hours: security review B5). Viewing one record that has a preview is audit-logged; every Excel download too.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import Date, case, cast, func, literal_column, select
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .db import LIKE_ESCAPE, contains_pattern
from .errors import ApiError
from .market_hours import IST
from .models import ClipboardEvent, Device
from .pc_user import pc_user_name
from .providers.base import Provider
from .reports import (
    Col,
    ReportFilter,
    XlsxStream,
    _devices_by_id,
    _place,
    device_conditions,
    ist_today,
    parse_filter,
)
from .scope import Scope
from .timeutil import as_utc, parse_ts, utcnow

log = logging.getLogger("orbit.clipboard")

KEY_CLIPBOARD = "orbit.clipboard"
VALUE_TYPE_TEXT = 4
LOOP_SECONDS = 60
HISTORY_OVERLAP = 90  # seconds read again at the start of each window (values that arrived late)
FIRST_LOOKBACK = 24 * 3600  # the first run after a start
COPY_KINDS = ("text", "files", "image", "other", "excluded")
# "unsupported": a session where copies can't be recorded (a Linux Wayland session), one row per session; `fmt`: why.
KINDS = (*COPY_KINDS, "throttled", "usb", "unsupported")
UNSUPPORTED_REASONS = ("wayland", "no_x11")
KIND_TEXT = {
    "text": "Text",
    "files": "Files",
    "image": "Picture",
    "other": "Other",
    "excluded": "Hidden (password manager)",
    "throttled": "Limit reached",
    "usb": "Files to USB",
    "unsupported": "Not supported",
}
MAX_RECORDS = 1000  # per value (the collector sends about 200)
MAX_FILES = 50
PREVIEW_MAX = 100
MAX_JSON_ROWS = 2000  # rows sent to the page; the Excel file has all of them (up to EXCEL_MAX_ROWS)
EXCEL_MAX_ROWS = 500_000
TOP_N = 10
MAX_DAYS = 92  # the page and the Excel file: at most this many IST days
DEFAULT_DAYS = 7  # no dates given: the last 7 days, today included
INT32_MAX = 2**31 - 1  # INTEGER columns (files_count); a bigger number is cut to this
SAFE_INT_MAX = 2**53 - 1  # BIGINT columns and file sizes in JSON (exact in the browser too)
AT_PAST = timedelta(days=7)  # a record's time is kept within [value clock - 7 days, value clock + 1 day]
AT_FUTURE = timedelta(days=1)
NOTE = (
    "Copies only: Windows has no paste event, so pastes can't be seen. Needs the Orbit tray app with the copy report."
)
_SHA = re.compile(r"^[0-9a-f]{64}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


# ---- parsing the agent's value (pure) ------------------------------------------------------------------------------


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    # A lone surrogate ("\ud800" is valid JSON) can't be encoded for the database: replaced.
    t = _CONTROL.sub(" ", value).encode("utf-8", "replace").decode("utf-8").strip()
    return t[:limit] or None


def _int(value: Any, low: int = 0, high: int = SAFE_INT_MAX, clamp: bool = True) -> int | None:
    """A whole number >= low, or None. Above `high` it is cut to `high` (`clamp`) or dropped. `high` is never more
    than the column takes, so no number from a PC can make an insert fail (audit #26)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        n = int(value)
    except (OverflowError, ValueError):
        return None
    if n < low:
        return None
    if n > high:
        return high if clamp else None
    return n


def _files(raw: Any) -> list[dict[str, Any]] | None:
    if not isinstance(raw, list):
        return None
    out: list[dict[str, Any]] = []
    for f in raw[:MAX_FILES]:
        if not isinstance(f, dict):
            continue
        name = _text(f.get("n"), 255)
        if name:
            out.append({"name": name, "size": _int(f.get("s"))})
    return out


def _format_name(kind: str, fmt: Any) -> str | None:
    """kind "other": the clipboard format's name; kind "unsupported": why (UNSUPPORTED_REASONS, else "unknown")."""
    if kind == "other":
        return _text(fmt, 64)
    if kind == "unsupported":
        return fmt if fmt in UNSUPPORTED_REASONS else "unknown"
    return None


def record_key(r: dict[str, Any]) -> str:
    """The dedupe key of one record: the same copy read twice (a value read again, a collector run repeated) is
    stored once."""
    files = r.get("files") or []
    parts = [
        as_utc(r["at"]).isoformat(),
        str(r.get("session_id")),
        r["username"].lower(),
        r["kind"],
        r.get("app") or "",
        str(r.get("length")),
        r.get("sha256") or "",
        str(r.get("files_count")),
        str(r.get("files_bytes")),
        r.get("drive") or "",
        r.get("image_wh") or "",
        r.get("format_name") or "",
        files[0]["name"] if files else "",
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:40]


def parse_record(raw: Any) -> dict[str, Any] | None:
    """One record of an orbit.clipboard value, checked and clipped, or None."""
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    at = parse_ts(raw.get("at")) if isinstance(raw.get("at"), str) else None
    user = _text(raw.get("user"), 128)
    if kind not in KINDS or at is None or not user:
        return None
    sha = raw.get("sha256")
    w, h = _int(raw.get("w"), 1, 100_000), _int(raw.get("h"), 1, 100_000)
    files = _files(raw.get("files")) if kind in ("files", "usb") else None
    r: dict[str, Any] = {
        "at": at,
        "username": user,
        "session_id": _int(raw.get("session_id"), 0, 65_535, clamp=False),
        "kind": kind,
        "app": _text(raw.get("app"), 128),
        "window_title": _text(raw.get("title"), 160),
        "length": _int(raw.get("len"), high=INT32_MAX) if kind == "text" else None,  # a .NET string can't be longer
        "sha256": sha if kind == "text" and isinstance(sha, str) and _SHA.match(sha) else None,
        "files": files,
        "files_count": _int(raw.get("count"), high=INT32_MAX) if kind in ("files", "usb") else None,
        "files_bytes": _int(raw.get("bytes")) if kind in ("files", "usb") else None,
        "image_wh": f"{w}x{h}" if kind == "image" and w and h else None,
        "format_name": _format_name(kind, raw.get("fmt")),
        "preview": _text(raw.get("preview"), PREVIEW_MAX) if kind == "text" else None,
        "drive": _text(raw.get("drive"), 64) if kind == "usb" else None,
    }
    if r["files_count"] is None and files is not None and kind in ("files", "usb"):
        r["files_count"] = len(files)
    r["key"] = record_key(r)
    return r


def _safe_record(raw: Any) -> dict[str, Any] | None:
    try:
        return parse_record(raw)
    except Exception:  # e.g. a time at the edge of the calendar: that record only is dropped
        log.debug("copy-paste report: a record could not be read", exc_info=True)
        return None


def parse_value(value: Any) -> list[dict[str, Any]]:
    """One orbit.clipboard value -> its valid records."""
    data = value
    if isinstance(value, str):
        try:
            data = json.loads(value)
        except (ValueError, RecursionError):
            return []
    raw = data.get("records") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    return [r for r in (_safe_record(x) for x in raw[:MAX_RECORDS]) if r is not None]


def clamp_at(rec: dict[str, Any], clock: int | None) -> dict[str, Any]:
    """Keeps a record's time within [value clock - AT_PAST, value clock + AT_FUTURE]: a PC with a wrong clock can't
    make rows that retention never deletes (future) or that go the same night (far past). The key stays the one of
    the time the PC sent (a record read again keeps its key)."""
    if not clock:
        return rec
    at_clock = datetime.fromtimestamp(clock, UTC)
    rec["at"] = min(max(rec["at"], at_clock - AT_PAST), at_clock + AT_FUTURE)
    return rec


# ---- storing -------------------------------------------------------------------------------------------------------


def store_records(
    db: Session, device_id: int, records: Sequence[dict[str, Any]], now: datetime, keep_preview: bool = False
) -> int:
    """Insert the records this device has not got yet (by key). Previews are dropped unless `keep_preview` (the
    device's clipboard_log is "preview"). Returns how many were added."""
    if not records:
        return 0
    keys = {r["key"] for r in records}
    have: set[str] = set()
    key_list = list(keys)
    for i in range(0, len(key_list), 500):
        have.update(
            db.scalars(
                select(ClipboardEvent.key).where(
                    ClipboardEvent.device_id == device_id, ClipboardEvent.key.in_(key_list[i : i + 500])
                )
            )
        )
    added = 0
    for r in records:
        if r["key"] in have:
            continue
        have.add(r["key"])
        db.add(
            ClipboardEvent(
                device_id=device_id,
                at=r["at"],
                username=r["username"],
                session_id=r["session_id"],
                kind=r["kind"],
                app=r["app"],
                window_title=r["window_title"],
                length=r["length"],
                sha256=r["sha256"],
                files=r["files"],
                files_count=r["files_count"],
                files_bytes=r["files_bytes"],
                image_wh=r["image_wh"],
                format_name=r["format_name"],
                preview=r["preview"] if keep_preview else None,
                drive=r["drive"],
                key=r["key"],
                created_at=now,
            )
        )
        added += 1
    return added


@dataclass
class ClipState:
    since: int | None = None  # the Zabbix clock of the previous run


@dataclass
class ClipResult:
    devices: int = 0
    values: int = 0
    added: int = 0
    dropped_off: int = 0  # records of devices whose clipboard_log is enforced "off" (not stored)
    failed: int = 0  # records that could not be stored (skipped and logged; the bookmark moves on anyway)
    failed_devices: int = 0  # devices whose batch failed as a whole (then retried record by record)


def _int_clock(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _clock(item: dict[str, Any]) -> int:
    return _int_clock(item.get("lastclock"))


def clipboard_levels(db: Session, devices: Sequence[Device], now: datetime) -> dict[int, str]:
    """Each device's clipboard_log now: "off" | "metadata" | "preview" (restrictions' effective setting: enforced
    value, else the default; an unlock or the emergency pause gives the default)."""
    from . import restrictions as rx  # restrictions imports power, which imports reports' neighbours

    if not devices:
        return {}
    ctx = rx.PolicyContext.load(db, now, [d.id for d in devices])
    return {d.id: ctx.clipboard_level(d) for d in devices}


def preview_devices(db: Session, devices: Sequence[Device], now: datetime) -> set[int]:
    """The ids of these devices whose clipboard_log is "preview" now."""
    return {i for i, level in clipboard_levels(db, devices, now).items() if level == "preview"}


def _store_device(
    db: Session, device_id: int, records: list[dict[str, Any]], now: datetime, keep_preview: bool, res: ClipResult
) -> None:
    """One device's records in a SAVEPOINT. If the batch fails (a value the database refuses), each record is tried
    in its own SAVEPOINT, so only the bad one is lost; nothing here can roll back other devices or stop the run."""
    try:
        with db.begin_nested():
            added = store_records(db, device_id, records, now, keep_preview=keep_preview)
            db.flush()
        res.added += added
        return
    except Exception:  # noqa: BLE001 - any refusal of the database: the savepoint is rolled back, retried below
        res.failed_devices += 1
        log.warning("copy-paste report: device %s: storing its batch failed, trying record by record", device_id)
    logged = False
    for rec in records:
        try:
            with db.begin_nested():
                added = store_records(db, device_id, [rec], now, keep_preview=keep_preview)
                db.flush()
            res.added += added
        except Exception as exc:  # noqa: BLE001 - that record only is lost (counted; the first one per device logged)
            res.failed += 1
            if not logged:
                logged = True
                log.warning(
                    "copy-paste report: device %s: a %s record was skipped: %s", device_id, rec.get("kind"), exc
                )


def run_zabbix_clipboard(db: Session, client: Any, state: ClipState, now: datetime | None = None) -> ClipResult:
    """One run: every orbit.clipboard value since the previous run (each holds only new records), stored per device.
    The bookmark (`state.since`) moves on even when a device or a record fails (they are logged and counted): one bad
    value must never make every later run read it again. Only a Zabbix or commit error (nothing stored) keeps it."""
    now = now or utcnow()
    now_ts = int(now.timestamp())
    res = ClipResult()
    devices = db.scalars(
        select(Device).where(
            Device.zabbix_host_id.is_not(None), Device.state != "retired", Device.discovered_by == "agent"
        )
    ).all()
    by_host = {str(d.zabbix_host_id): d for d in devices}
    res.devices = len(by_host)
    if not by_host:
        state.since = now_ts
        return res
    items = client.item_get(hostids=list(by_host), filter={"key_": [KEY_CLIPBOARD]})
    items = [it for it in items if it.get("key_") == KEY_CLIPBOARD and str(it.get("hostid")) in by_host]
    dev_of = {str(it["itemid"]): by_host[str(it["hostid"])] for it in items}
    since = (state.since if state.since is not None else now_ts - FIRST_LOOKBACK) - HISTORY_OVERLAP
    fresh = [str(it["itemid"]) for it in items if _clock(it) >= since]
    rows = client.history_get(fresh, VALUE_TYPE_TEXT, since, now_ts) if fresh else []
    per_device: dict[int, dict[str, dict[str, Any]]] = {}
    devs: dict[int, Device] = {}
    for r in sorted(rows, key=lambda x: _int_clock(x.get("clock"))):
        dev = dev_of.get(str(r.get("itemid")))
        if dev is None:
            continue
        res.values += 1
        devs[dev.id] = dev
        clock = _int_clock(r.get("clock"))
        for rec in parse_value(r.get("value")):
            per_device.setdefault(dev.id, {}).setdefault(rec["key"], clamp_at(rec, clock))
    levels = clipboard_levels(db, list(devs.values()), now) if per_device else {}
    for device_id, by_key in per_device.items():
        level = levels.get(device_id)
        if level == "off":  # the profile says "not recorded": whatever the tray sent is not kept (audit #30)
            res.dropped_off += len(by_key)
            continue
        _store_device(db, device_id, list(by_key.values()), now, level == "preview", res)
    db.commit()
    state.since = now_ts
    if res.failed or res.failed_devices:
        log.warning(
            "copy-paste report: %s records skipped (%s device batches failed); the run moved on",
            res.failed,
            res.failed_devices,
        )
    return res


def store_pushed(db: Session, d: Device, value: Any, now: datetime | None = None) -> int:
    """Copy records an agent pushes itself (the Linux agent's X11 recorder, through its live service: POST
    /api/agent/push "clipboard", app/agent_push_data.py), in the orbit.clipboard shape. Checked, clipped, deduplicated
    and stored exactly like a Zabbix value (the push time stands in for the value's clock): nothing while the device's
    clipboard_log is "off", a preview only while it is "preview". Commits. Returns how many records were new."""
    now = now or utcnow()
    clock = int(now.timestamp())
    by_key: dict[str, dict[str, Any]] = {}
    for rec in parse_value(value):
        by_key.setdefault(rec["key"], clamp_at(rec, clock))
    if not by_key:
        return 0
    level = clipboard_levels(db, [d], now).get(d.id)
    if level == "off":
        return 0
    res = ClipResult()
    _store_device(db, d.id, list(by_key.values()), now, level == "preview", res)
    db.commit()
    return res.added


async def clipboard_loop(
    factory: sessionmaker[Session], provider: Provider, settings: Settings, stop: asyncio.Event
) -> None:
    """Every LOOP_SECONDS (zabbix mode): orbit.clipboard into clipboard_events. Never raises."""
    from .providers.zabbix import ZabbixError, ZabbixProvider

    zbx = provider if isinstance(provider, ZabbixProvider) else None
    if zbx is None:
        return
    state = ClipState()

    def once() -> None:
        with factory() as db:
            r = run_zabbix_clipboard(db, zbx.client, state)
            if r.added:
                log.info("copy-paste report: %s new records from %s values", r.added, r.values)

    while not stop.is_set():
        try:
            await asyncio.to_thread(once)
        except ZabbixError as exc:
            log.warning("copy-paste report failed: %s", exc)
        except Exception:
            log.exception("copy-paste report crashed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=LOOP_SECONDS)


# ---- reading -------------------------------------------------------------------------------------------------------


def utc_bounds(f: ReportFilter) -> tuple[datetime, datetime]:
    """The IST days of the filter as a UTC range [start, end)."""
    start = datetime.combine(f.start, time(0), IST)
    end = datetime.combine(f.end + timedelta(days=1), time(0), IST)
    return as_utc(start), as_utc(end)


def parse_clip_filter(
    now: datetime,
    from_: str | None,
    to: str | None,
    branch_id: int | None = None,
    room_id: int | None = None,
    username: str | None = None,
    device_id: int | None = None,
) -> ReportFilter:
    """The report's filter: like the other reports, but no dates means the last DEFAULT_DAYS days (today included)
    and a range is at most MAX_DAYS days."""
    if not (from_ or "").strip() and not (to or "").strip():
        from_ = (ist_today(now) - timedelta(days=DEFAULT_DAYS - 1)).isoformat()
    f = parse_filter(now, from_, to, branch_id, room_id, username, device_id)
    if (f.end - f.start).days + 1 > MAX_DAYS:
        raise ApiError(422, "validation_error", f"Pick at most {MAX_DAYS} days")
    return f


def conditions(scope: Scope, f: ReportFilter, kind: str | None) -> list[Any]:
    start, end = utc_bounds(f)
    conds: list[Any] = [ClipboardEvent.at >= start, ClipboardEvent.at < end, *device_conditions(scope, f)]
    if f.username:
        conds.append(func.lower(ClipboardEvent.username).like(contains_pattern(f.username), escape=LIKE_ESCAPE))
    if kind:
        conds.append(ClipboardEvent.kind == kind)
    return conds


IST_MINUTES = 330  # IST = UTC+05:30 all year (no summer time)


def _ist_day_sql(db: Session, col: Any) -> Any:
    """SQL: the IST day of a UTC datetime column (stored naive UTC). SQLite gives "YYYY-MM-DD", PostgreSQL a date."""
    if db.get_bind().dialect.name == "sqlite":
        return func.date(col, literal_column(f"'+{IST_MINUTES} minutes'"))
    return cast(col + literal_column(f"interval '{IST_MINUTES} minutes'"), Date)


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _devices(db: Session, ids: set[int]) -> dict[int, Device]:
    return _devices_by_id(db, ids)


def _wh(value: str | None) -> tuple[int | None, int | None]:
    if not value or "x" not in value:
        return None, None
    a, b = value.split("x", 1)
    return (int(a), int(b)) if a.isdigit() and b.isdigit() else (None, None)


def row_out(e: ClipboardEvent, d: Device | None) -> dict[str, Any]:
    branch, room = _place(d)
    w, h = _wh(e.image_wh)
    return {
        "id": e.id,
        "at": e.at,
        "device_id": e.device_id,
        "hostname": d.hostname if d is not None else f"#{e.device_id}",
        "alias": d.alias if d is not None else None,
        "user_name": pc_user_name(d.assigned_user) if d is not None else None,
        "branch_name": branch,
        "room_name": room,
        "username": e.username,
        "session_id": e.session_id,
        "kind": e.kind,
        "app": e.app,
        "length": e.length,
        "files_count": e.files_count,
        "files_bytes": e.files_bytes,
        "image_w": w,
        "image_h": h,
        "drive": e.drive,
        "has_preview": e.preview is not None,
        "reason": e.format_name if e.kind == "unsupported" else None,  # why copies can't be recorded there
    }


def detail_out(e: ClipboardEvent, d: Device | None) -> dict[str, Any]:
    files = [
        {"name": str(f.get("name") or ""), "size": f.get("size") if isinstance(f.get("size"), int) else None}
        for f in (e.files or [])
        if isinstance(f, dict) and f.get("name")
    ]
    return {
        **row_out(e, d),
        "window_title": e.window_title,
        "sha256": e.sha256,
        "files": files,
        "format": e.format_name,
        "preview": e.preview,
    }


def report(db: Session, scope: Scope, f: ReportFilter, kind: str | None, now: datetime) -> dict[str, Any]:
    """The page: summary counts, a bar per IST day, top users and apps, and the newest MAX_JSON_ROWS rows. The counts
    are GROUP BY queries (kind, day, user, app): no row of the range is loaded for them."""
    conds = conditions(scope, f, kind)
    c = ClipboardEvent

    def agg(*cols: Any) -> Any:
        return select(*cols).select_from(c).join(Device, Device.id == c.device_id).where(*conds)

    copy_n = func.sum(case((c.kind.in_(COPY_KINDS), 1), else_=0))
    usb_n = func.sum(case((c.kind == "usb", func.coalesce(c.files_count, 0)), else_=0))
    usb_rows = func.sum(case((c.kind == "usb", 1), else_=0))

    by_kind: Counter[str] = Counter()
    for k, n in db.execute(agg(c.kind, func.count()).group_by(c.kind)):
        by_kind[str(k)] = int(n or 0)
    total = sum(by_kind.values())
    pcs, usb_files = db.execute(agg(func.count(func.distinct(c.device_id)), usb_n)).one()

    days: dict[date, list[int]] = {}
    d0 = f.start
    while d0 <= f.end:
        days[d0] = [0, 0]
        d0 += timedelta(days=1)
    day_col = _ist_day_sql(db, c.at)
    for d, copies, usb in db.execute(agg(day_col, copy_n, usb_n).group_by(day_col)):
        bucket = days.get(_as_date(d))  # type: ignore[arg-type]
        if bucket is not None:
            bucket[0] += int(copies or 0)
            bucket[1] += int(usb or 0)

    lower_user = func.lower(c.username)
    per_user = db.execute(agg(lower_user, func.max(c.username), copy_n, usb_n, usb_rows).group_by(lower_user)).all()
    ranked = [(str(name), int(cp or 0), int(us or 0)) for _, name, cp, us, ur in per_user if (cp or 0) or (ur or 0)]
    top_users = sorted(ranked, key=lambda x: (-(x[1] + x[2]), x[0].lower()))[:TOP_N]

    lower_app = func.lower(c.app)
    n_app = func.count()
    top_apps = db.execute(
        agg(lower_app, n_app)
        .where(c.kind.in_(COPY_KINDS), c.app.is_not(None), c.app != "")
        .group_by(lower_app)
        .order_by(n_app.desc(), lower_app)
        .limit(TOP_N)
    ).all()
    items_q = (
        select(ClipboardEvent)
        .join(Device, Device.id == ClipboardEvent.device_id)
        .where(*conds)
        .order_by(ClipboardEvent.at.desc(), ClipboardEvent.id.desc())
        .limit(MAX_JSON_ROWS)
    )
    events = list(db.scalars(items_q))
    devices = _devices(db, {e.device_id for e in events})
    return {
        "start": f.start,
        "end": f.end,
        "as_of": now,
        "summary": {
            "copies": sum(by_kind[k] for k in COPY_KINDS),
            "usb_files": int(usb_files or 0),
            "pcs": int(pcs or 0),
            "users": len(per_user),
            "excluded": by_kind["excluded"],
            "throttled": by_kind["throttled"],
        },
        "by_kind": {k: by_kind[k] for k in KINDS},
        "per_day": [{"day": d, "copies": v[0], "usb_files": v[1]} for d, v in days.items()],
        "top_users": [{"username": u, "copies": cp, "usb_files": us} for u, cp, us in top_users],
        "top_apps": [{"app": str(a), "copies": int(n)} for a, n in top_apps],
        "items": [row_out(e, devices.get(e.device_id)) for e in events],
        "total_rows": total,
        "truncated": total > len(events),
        "note": NOTE,
    }


def detail(db: Session, scope: Scope, event_id: int) -> tuple[ClipboardEvent, Device] | None:
    """One record and its device, or None when it doesn't exist or its device is outside the user's manage scope."""
    e = db.get(ClipboardEvent, event_id)
    if e is None:
        return None
    filt = scope.manage_filter()
    q = select(Device.id).where(Device.id == e.device_id)
    if filt is not None:
        q = q.where(filt)
    if db.scalar(q) is None:
        return None
    d = _devices(db, {e.device_id}).get(e.device_id)
    return (e, d) if d is not None else None


# ---- Excel ---------------------------------------------------------------------------------------------------------


def size_text(kind: str, length: int | None, count: int | None, size: int | None, wh: str | None) -> str | None:
    if kind == "text":
        return f"{length:,} characters" if length is not None else None
    if kind in ("files", "usb"):
        n = f"{count or 0} file{'s' if (count or 0) != 1 else ''}"
        return f"{n}, {bytes_text(size)}" if size is not None else n
    if kind == "image" and wh:
        return wh.replace("x", " x ")
    return None


def bytes_text(n: int | None) -> str:
    if n is None:
        return ""
    value = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def _file_names(files: Any) -> str | None:
    if not isinstance(files, list) or not files:
        return None
    parts = []
    for f in files:
        if isinstance(f, dict) and f.get("name"):
            size = f.get("size")
            parts.append(f"{f['name']} ({bytes_text(size)})" if isinstance(size, int) else str(f["name"]))
    text = ", ".join(parts)
    return text[:2000] or None


def excel_rows(db: Session, scope: Scope, f: ReportFilter, kind: str | None) -> tuple[list[tuple[Any, ...]], bool]:
    """Every row of the filter, oldest first (at most EXCEL_MAX_ROWS), as plain tuples; and whether more were left."""
    c = ClipboardEvent
    q = (
        select(
            c.at,
            c.username,
            c.device_id,
            c.session_id,
            c.kind,
            c.app,
            c.window_title,
            c.length,
            c.files_count,
            c.files_bytes,
            c.image_wh,
            c.drive,
            c.format_name,
            c.sha256,
            c.files,
            c.preview,
        )
        .join(Device, Device.id == c.device_id)
        .where(*conditions(scope, f, kind))
        .order_by(c.at, c.id)
        .limit(EXCEL_MAX_ROWS + 1)
    )
    rows = [tuple(r) for r in db.execute(q)]
    more = len(rows) > EXCEL_MAX_ROWS
    return rows[:EXCEL_MAX_ROWS], more


def clipboard_xlsx(db: Session, rows: Sequence[tuple[Any, ...]], more: bool, meta: Sequence[tuple[str, Any]]) -> bytes:
    devices = _devices(db, {int(r[2]) for r in rows})
    places = {i: _place(d) for i, d in devices.items()}
    book = XlsxStream()
    book.table(
        "Copies",
        [
            Col("Time (IST)", 18),
            Col("User"),
            Col("PC"),
            Col("Branch"),
            Col("Room"),
            Col("Session", 9),
            Col("App"),
            Col("Window"),
            Col("Type", 14),
            Col("Size"),
            Col("Characters", 11, "0"),
            Col("Files", 7, "0"),
            Col("Bytes", 14, "0"),
            Col("USB drive"),
            Col("File names"),
            Col("Format"),
            Col("SHA-256 of the text", 20),
            Col("Preview (first 100 characters)"),
        ],
        rows,
        lambda r: (
            r[0],
            r[1],
            devices[r[2]].hostname if r[2] in devices else f"#{r[2]}",
            places.get(r[2], (None, None))[0],
            places.get(r[2], (None, None))[1],
            r[3],
            r[5],
            r[6],
            KIND_TEXT.get(r[4], r[4]),
            size_text(r[4], r[7], r[8], r[9], r[10]),
            r[7],
            r[8],
            r[9],
            r[11],
            _file_names(r[14]),
            r[12],
            r[13],
            r[15],
        ),
    )
    per_user: dict[str, list[Any]] = {}
    per_app: dict[str, list[Any]] = defaultdict(lambda: [0, set()])
    for r in rows:
        u = str(r[1])
        rec = per_user.setdefault(u.lower(), [u, 0, 0, set()])
        rec[3].add(r[2])
        if r[4] == "usb":
            rec[2] += int(r[8] or 0)
        elif r[4] in COPY_KINDS:
            rec[1] += 1
            if r[5]:
                a = per_app[str(r[5]).lower()]
                a[0] += 1
                a[1].add(u.lower())
    users = sorted(per_user.values(), key=lambda x: (-(x[1] + x[2]), x[0].lower()))
    book.table(
        "By user",
        [Col("User"), Col("Copies", 10, "0"), Col("Files to USB", 13, "0"), Col("PCs", 8, "0")],
        users,
        lambda x: (x[0], x[1], x[2], len(x[3])),
    )
    apps = sorted(per_app.items(), key=lambda kv: (-kv[1][0], kv[0]))
    book.table(
        "By app",
        [Col("App"), Col("Copies", 10, "0"), Col("Users", 8, "0")],
        apps,
        lambda kv: (kv[0], kv[1][0], len(kv[1][1])),
    )
    previews = sum(1 for r in rows if r[15])
    book.key_values(
        "About",
        "Orbit copy-paste report",
        [
            *meta,
            ("Rows", len(rows)),
            ("Rows with a text preview", previews),
            *([("Note: more rows than this file holds", f"only the first {EXCEL_MAX_ROWS:,}")] if more else []),
            ("Note", NOTE),
            ("Types", "; ".join(KIND_TEXT.values())),
            ("Times", "India time (IST)"),
        ],
    )
    return book.to_bytes()
