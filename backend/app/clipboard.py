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
  PC whose policy says otherwise loses it).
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
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .db import LIKE_ESCAPE, contains_pattern
from .market_hours import IST
from .models import ClipboardEvent, Device
from .providers.base import Provider
from .reports import Col, ReportFilter, XlsxStream, _devices_by_id, _place, device_conditions
from .scope import Scope
from .timeutil import as_utc, parse_ts, utcnow

log = logging.getLogger("orbit.clipboard")

KEY_CLIPBOARD = "orbit.clipboard"
VALUE_TYPE_TEXT = 4
LOOP_SECONDS = 60
HISTORY_OVERLAP = 90  # seconds read again at the start of each window (values that arrived late)
FIRST_LOOKBACK = 24 * 3600  # the first run after a start
COPY_KINDS = ("text", "files", "image", "other", "excluded")
KINDS = (*COPY_KINDS, "throttled", "usb")
KIND_TEXT = {
    "text": "Text",
    "files": "Files",
    "image": "Picture",
    "other": "Other",
    "excluded": "Hidden (password manager)",
    "throttled": "Limit reached",
    "usb": "Files to USB",
}
MAX_RECORDS = 1000  # per value (the collector sends about 200)
MAX_FILES = 50
PREVIEW_MAX = 100
MAX_JSON_ROWS = 2000  # rows sent to the page; the Excel file has all of them (up to EXCEL_MAX_ROWS)
EXCEL_MAX_ROWS = 500_000
TOP_N = 10
NOTE = (
    "Copies only: Windows has no paste event, so pastes can't be seen. Needs the Orbit tray app with the copy report."
)
_SHA = re.compile(r"^[0-9a-f]{64}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


# ---- parsing the agent's value (pure) ------------------------------------------------------------------------------


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    t = _CONTROL.sub(" ", value).strip()
    return t[:limit] or None


def _int(value: Any, low: int = 0, high: int = 2**62) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        n = int(value)
    except (OverflowError, ValueError):
        return None
    return n if low <= n <= high else None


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
        "session_id": _int(raw.get("session_id"), 0, 65_535),
        "kind": kind,
        "app": _text(raw.get("app"), 128),
        "window_title": _text(raw.get("title"), 160),
        "length": _int(raw.get("len")) if kind == "text" else None,
        "sha256": sha if kind == "text" and isinstance(sha, str) and _SHA.match(sha) else None,
        "files": files,
        "files_count": _int(raw.get("count")) if kind in ("files", "usb") else None,
        "files_bytes": _int(raw.get("bytes")) if kind in ("files", "usb") else None,
        "image_wh": f"{w}x{h}" if kind == "image" and w and h else None,
        "format_name": _text(raw.get("fmt"), 64) if kind == "other" else None,
        "preview": _text(raw.get("preview"), PREVIEW_MAX) if kind == "text" else None,
        "drive": _text(raw.get("drive"), 64) if kind == "usb" else None,
    }
    if r["files_count"] is None and files is not None and kind in ("files", "usb"):
        r["files_count"] = len(files)
    r["key"] = record_key(r)
    return r


def parse_value(value: Any) -> list[dict[str, Any]]:
    """One orbit.clipboard value -> its valid records."""
    data = value
    if isinstance(value, str):
        try:
            data = json.loads(value)
        except ValueError:
            return []
    raw = data.get("records") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    return [r for r in (parse_record(x) for x in raw[:MAX_RECORDS]) if r is not None]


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


def _clock(item: dict[str, Any]) -> int:
    try:
        return int(item.get("lastclock") or 0)
    except (TypeError, ValueError):
        return 0


def preview_devices(db: Session, devices: Sequence[Device], now: datetime) -> set[int]:
    """The ids of these devices whose clipboard_log is "preview" now (restrictions' effective setting)."""
    from . import restrictions as rx  # restrictions imports power, which imports reports' neighbours

    if not devices:
        return set()
    ctx = rx.PolicyContext.load(db, now, [d.id for d in devices])
    return {d.id for d in devices if ctx.clipboard_level(d) == "preview"}


def run_zabbix_clipboard(db: Session, client: Any, state: ClipState, now: datetime | None = None) -> ClipResult:
    """One run: every orbit.clipboard value since the previous run (each holds only new records), stored per device."""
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
    for r in sorted(rows, key=lambda x: int(x.get("clock") or 0)):
        dev = dev_of.get(str(r.get("itemid")))
        if dev is None:
            continue
        res.values += 1
        devs[dev.id] = dev
        for rec in parse_value(r.get("value")):
            per_device.setdefault(dev.id, {}).setdefault(rec["key"], rec)
    with_preview = [devs[i] for i, recs in per_device.items() if any(x["preview"] for x in recs.values())]
    keep = preview_devices(db, with_preview, now) if with_preview else set()
    for device_id, by_key in per_device.items():
        res.added += store_records(db, device_id, list(by_key.values()), now, keep_preview=device_id in keep)
    db.commit()
    state.since = now_ts
    return res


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


def conditions(scope: Scope, f: ReportFilter, kind: str | None) -> list[Any]:
    start, end = utc_bounds(f)
    conds: list[Any] = [ClipboardEvent.at >= start, ClipboardEvent.at < end, *device_conditions(scope, f)]
    if f.username:
        conds.append(func.lower(ClipboardEvent.username).like(contains_pattern(f.username), escape=LIKE_ESCAPE))
    if kind:
        conds.append(ClipboardEvent.kind == kind)
    return conds


def _ist_day(at: datetime) -> date:
    return as_utc(at).astimezone(IST).date()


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
    """The page: summary counts, a bar per IST day, top users and apps, and the newest MAX_JSON_ROWS rows."""
    conds = conditions(scope, f, kind)
    days: dict[date, list[int]] = {}
    d0 = f.start
    while d0 <= f.end:
        days[d0] = [0, 0]
        d0 += timedelta(days=1)
    by_kind: Counter[str] = Counter()
    user_copies: Counter[str] = Counter()
    user_usb: Counter[str] = Counter()
    names: dict[str, str] = {}
    app_copies: Counter[str] = Counter()
    pcs: set[int] = set()
    usb_files = 0
    total = 0
    light = (
        select(ClipboardEvent.at, ClipboardEvent.kind, ClipboardEvent.files_count, ClipboardEvent.device_id)
        .add_columns(ClipboardEvent.username, ClipboardEvent.app)
        .join(Device, Device.id == ClipboardEvent.device_id)
        .where(*conds)
    )
    for at, k, count, device_id, username, app in db.execute(light):
        total += 1
        by_kind[k] += 1
        pcs.add(int(device_id))
        u = str(username).lower()
        names.setdefault(u, str(username))
        day = days.get(_ist_day(at))
        if k == "usb":
            n = int(count or 0)
            usb_files += n
            user_usb[u] += n
            if day is not None:
                day[1] += n
        elif k in COPY_KINDS:
            user_copies[u] += 1
            if day is not None:
                day[0] += 1
            if app:
                app_copies[str(app).lower()] += 1
    users = set(user_copies) | set(user_usb)
    top_users = sorted(users, key=lambda u: (-(user_copies[u] + user_usb[u]), u))[:TOP_N]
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
            "usb_files": usb_files,
            "pcs": len(pcs),
            "users": len(set(names)),
            "excluded": by_kind["excluded"],
            "throttled": by_kind["throttled"],
        },
        "by_kind": {k: by_kind[k] for k in KINDS},
        "per_day": [{"day": d, "copies": v[0], "usb_files": v[1]} for d, v in days.items()],
        "top_users": [{"username": names[u], "copies": user_copies[u], "usb_files": user_usb[u]} for u in top_users],
        "top_apps": [{"app": a, "copies": n} for a, n in app_copies.most_common(TOP_N)],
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
