"""Server errors kept in the database (request 149): Admin > Server errors, without reading the VM's log.

- Sources: an unhandled exception in an API request (errors.py `_unhandled`) and every ERROR record of the "orbit"
  loggers (the background loops log their crashes there with log.exception).
- Grouped: one row per fingerprint = the error type + its message without numbers, ids, paths or addresses + the top
  Orbit code frame. Only the last traceback (cut to TRACE_MAX) and the last request's method and path are kept: never
  a query string, body, header or cookie, and secrets that look like "password=..." or "user:pass@" are blanked.
- Cheap and safe: recording only adds to an in-memory buffer; the buffer goes to the database at most once every
  WRITE_EVERY seconds in its own short session (a background thread when the app runs its loops; tests and the page's
  list call flush()). A failing write is logged once and dropped; it never fails a request or a loop.
- Kept always (grouping keeps it small), with a safety cap of MAX_GROUPS rows: the oldest resolved go first.
- The "Orbit health" alert (alerts.py rule health.server_errors): more than BURST_LIMIT errors in BURST_WINDOW, or a
  new kind of error seen NEW_LIMIT times within NEW_WINDOW. It closes by itself when it calms down.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
import traceback as tb_mod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .models import ServerError
from .timeutil import as_utc, utcnow

log = logging.getLogger("orbit.server_errors")  # its own records are never recorded (no loop)

TRACE_MAX = 20_000  # characters of the last traceback kept (its end: the error itself is at the end)
MESSAGE_MAX = 1000
PATH_MAX = 300
MAX_GROUPS = 5000
WRITE_EVERY = 10.0  # seconds: the buffer goes to the database at most this often
RECENT_KEEP = timedelta(hours=1)
BURST_LIMIT = 20
BURST_WINDOW = timedelta(minutes=15)
NEW_LIMIT = 5
NEW_WINDOW = timedelta(hours=1)
RULE = "health.server_errors"
PAGE = "/admin/server-errors"

_APP_DIR = str(Path(__file__).resolve().parent)
_ROOT_DIR = str(Path(__file__).resolve().parent.parent)
_PLUMBING = {"middleware.py"}  # every request passes through it: never the place an error belongs to

_SECRETS = [
    (re.compile(r"(://[^:/@\s]+:)[^@\s]+@"), r"\1***@"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer ***"),
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|authorization|cookie|session|psk|passphrase)"
            r"(['\"]?\s*[=:]\s*['\"]?)([^\s,;'\"&]+)"
        ),
        r"\1\2***",
    ),
]
_NORMALIZE = [
    (re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"), "<id>"),
    (re.compile(r"0x[0-9a-fA-F]+"), "<hex>"),
    (re.compile(r"(?:[A-Za-z]:)?(?:[\\/][\w.\-]+){2,}[\\/]?"), "<path>"),
    (re.compile(r"\b[0-9a-fA-F]{12,}\b"), "<id>"),
    (re.compile(r"\d+(?:\.\d+)*"), "<n>"),
]


def scrub(text: str) -> str:
    """Blank what looks like a secret (a password in a URL, "token=...", a bearer token)."""
    for rx, repl in _SECRETS:
        text = rx.sub(repl, text)
    return text


def normalize(message: str) -> str:
    """The message without the parts that change each time (numbers, ids, paths, addresses)."""
    out = message
    for rx, repl in _NORMALIZE:
        out = rx.sub(repl, out)
    return out[:500]


def _location(tb: TracebackType | None) -> str:
    """The top (innermost) frame in Orbit's own code: "app/x.py:function"; else the innermost frame."""
    frames = tb_mod.extract_tb(tb) if tb is not None else []
    for fr in reversed(frames):
        fn = str(Path(fr.filename).resolve()) if fr.filename and not fr.filename.startswith("<") else fr.filename
        if fn.startswith(_APP_DIR) and Path(fn).name not in _PLUMBING:
            rel = fn[len(_ROOT_DIR) :].lstrip("\\/").replace("\\", "/")
            return f"{rel}:{fr.name}"[:PATH_MAX]
    if frames:
        return f"{Path(frames[-1].filename).name}:{frames[-1].name}"[:PATH_MAX]
    return ""


def fingerprint(exc_type: str, message: str, location: str) -> str:
    return hashlib.sha256(f"{exc_type}|{normalize(message)}|{location}".encode()).hexdigest()


def _cut_trace(text: str) -> str:
    text = scrub(text)
    return text if len(text) <= TRACE_MAX else "... (start cut)\n" + text[-TRACE_MAX:]


@dataclass
class _Pending:
    source: str
    exc_type: str
    message: str
    location: str
    logger: str | None
    method: str | None
    path: str | None
    trace: str
    first: datetime
    last: datetime
    count: int = 0
    minutes: dict[str, int] = field(default_factory=dict)


class _State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.pending: dict[str, _Pending] = {}
        self.factory: Callable[[], Session] | None = None
        self.background = False
        self.last_flush = 0.0
        self.timer: threading.Timer | None = None
        self.write_failed_logged = False


_state = _State()
_local = threading.local()
_flush_lock = threading.Lock()  # one write at a time (the timer and the page's list)


def install(factory: Callable[[], Session], background: bool) -> None:
    """Called by create_app: where to write, whether a background thread writes, and the "orbit" log handler."""
    with _state.lock:
        _state.factory = factory
        _state.background = background
        _state.pending = {}
        _state.last_flush = 0.0
        _state.write_failed_logged = False
    root = logging.getLogger("orbit")
    if not any(isinstance(h, LogHandler) for h in root.handlers):
        root.addHandler(LogHandler())


def _add(
    *,
    source: str,
    exc_type: str,
    message: str,
    location: str,
    trace: str,
    logger: str | None = None,
    method: str | None = None,
    path: str | None = None,
    now: datetime | None = None,
) -> None:
    now = now or utcnow()
    message = scrub(message)[:MESSAGE_MAX]
    fp = fingerprint(exc_type, message, location)
    minute = str(int(now.timestamp() // 60))
    with _state.lock:
        p = _state.pending.get(fp)
        if p is None:
            p = _state.pending[fp] = _Pending(
                source, exc_type[:200], message, location, logger, method, path, _cut_trace(trace), now, now
            )
        else:
            p.message, p.trace, p.last = message, _cut_trace(trace), now
            if method or path:
                p.method, p.path = method, path
        p.count += 1
        p.minutes[minute] = p.minutes.get(minute, 0) + 1
    _schedule()


def record_exception(
    exc: BaseException, *, method: str | None = None, path: str | None = None, source: str = "request"
) -> None:
    """An exception (an API request's, or a background job's). Never raises."""
    try:
        trace = "".join(tb_mod.format_exception(type(exc), exc, exc.__traceback__))
        _add(
            source=source,
            exc_type=type(exc).__name__,
            message=str(exc),
            location=_location(exc.__traceback__),
            trace=trace,
            method=(method or None) and method[:10],
            path=(path or None) and path.split("?", 1)[0][:PATH_MAX],
        )
    except Exception:  # noqa: BLE001 - recording must never break the caller
        pass


def record_error(
    message: str, *, logger: str | None = None, location: str = "", exc: BaseException | None = None
) -> None:
    """A logged error (an "orbit" logger's ERROR record), with its exception when there is one. Never raises."""
    try:
        if exc is not None:
            trace = "".join(tb_mod.format_exception(type(exc), exc, exc.__traceback__))
            text = f"{message}: {type(exc).__name__}: {exc}" if message else f"{type(exc).__name__}: {exc}"
            where = _location(exc.__traceback__) or location
            _add(source="log", exc_type=type(exc).__name__, message=text, location=where, trace=trace, logger=logger)
        else:
            _add(
                source="log", exc_type="Logged error", message=message, location=location, trace=message, logger=logger
            )
    except Exception:  # noqa: BLE001 - never raises
        pass


class LogHandler(logging.Handler):
    """ERROR records of the "orbit" loggers into the buffer. Skips its own module's records and any record logged
    while it already runs (no loop), and never raises."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno < logging.ERROR or record.name.startswith(log.name) or getattr(_local, "busy", False):
            return
        _local.busy = True
        try:
            exc = record.exc_info[1] if record.exc_info else None
            where = f"{Path(record.pathname).name}:{record.funcName}" if record.pathname else ""
            record_error(record.getMessage(), logger=record.name[:100], location=where, exc=exc)
        except Exception:  # noqa: BLE001 - a log handler never raises
            pass
        finally:
            _local.busy = False


def _schedule() -> None:
    """With the app's loops on: write the buffer now in a thread, or once WRITE_EVERY has passed since the last."""
    if not _state.background:
        return
    with _state.lock:
        if _state.timer is not None:
            return
        wait = max(0.0, WRITE_EVERY - (time.monotonic() - _state.last_flush))
        t = threading.Timer(wait, _timer_flush)
        t.daemon = True
        _state.timer = t
    t.start()


def _timer_flush() -> None:
    with _state.lock:
        _state.timer = None
    flush()


def flush(db: Session | None = None) -> int:
    """Write the buffer to the database; returns the number of groups written. Never raises. With `db`: inside the
    caller's transaction (the caller commits; the alert sync: no 2nd SQLite writer); else its own session."""
    with _state.lock:
        items, _state.pending = _state.pending, {}
        factory = _state.factory
        _state.last_flush = time.monotonic()
    if not items or (factory is None and db is None):
        return 0
    _local.busy = True
    try:
        with _flush_lock:
            if db is not None:
                for fp, p in items.items():
                    _write_one(db, fp, p)
                _cap(db)
            else:
                assert factory is not None
                with factory() as own:
                    for fp, p in items.items():
                        _write_one(own, fp, p)
                    _cap(own)
                    own.commit()
        return len(items)
    except Exception:
        if not _state.write_failed_logged:
            _state.write_failed_logged = True
            log.warning("Server errors: could not save them to the database", exc_info=True)
        return 0
    finally:
        _local.busy = False


def _prune(minutes: dict[str, Any], now: datetime) -> dict[str, int]:
    keep_from = int((now - RECENT_KEEP).timestamp() // 60)
    out: dict[str, int] = {}
    for k, v in (minutes or {}).items():
        try:
            if int(k) >= keep_from:
                out[str(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out


def _write_one(db: Session, fp: str, p: _Pending) -> None:
    try:
        with db.begin_nested():
            row = db.scalar(select(ServerError).where(ServerError.fingerprint == fp))
            if row is None:
                row = ServerError(fingerprint=fp, first_seen=p.first, count=0, recent={})
                db.add(row)
            row.source = p.source
            row.exc_type = p.exc_type
            row.message = p.message
            row.location = p.location
            row.logger = p.logger
            if p.method or p.path or row.method is None:
                row.method, row.path = p.method, p.path
            row.traceback = p.trace
            row.count = (row.count or 0) + p.count
            row.last_seen = p.last if row.last_seen is None else max(as_utc(row.last_seen), p.last)
            merged = dict(row.recent or {})
            for k, v in p.minutes.items():
                merged[k] = int(merged.get(k, 0)) + v
            row.recent = _prune(merged, p.last)
            if row.status != "open":  # it came back
                row.status, row.resolved_at, row.resolved_by = "open", None, None
            db.flush()
    except Exception:  # e.g. another process added the same fingerprint at the same moment: drop this one
        log.debug("server error group %s not saved", fp[:12], exc_info=True)


def _cap(db: Session) -> None:
    """At most MAX_GROUPS rows: the oldest resolved go first, then the oldest open ones."""
    total = db.scalar(select(func.count()).select_from(ServerError)) or 0
    extra = total - MAX_GROUPS
    if extra <= 0:
        return
    for status in ("resolved", "open"):
        ids = list(
            db.scalars(
                select(ServerError.id).where(ServerError.status == status).order_by(ServerError.last_seen).limit(extra)
            )
        )
        if ids:
            db.execute(delete(ServerError).where(ServerError.id.in_(ids)))
            extra -= len(ids)
        if extra <= 0:
            break


def storage_bytes(db: Session) -> int:
    """The table's size on disk (PostgreSQL), or the size of its text (SQLite in the tests)."""
    if db.get_bind().dialect.name == "postgresql":
        return int(db.scalar(select(func.pg_total_relation_size("server_errors"))) or 0)
    sizes = func.length(ServerError.traceback) + func.length(ServerError.message) + 200
    return int(db.scalar(select(func.coalesce(func.sum(sizes), 0))) or 0)


def recent_count(row: ServerError, since: datetime) -> int:
    start = int(since.timestamp() // 60)
    total = 0
    for k, v in (row.recent or {}).items():
        try:
            if int(k) >= start:
                total += int(v)
        except (TypeError, ValueError):
            continue
    return total


def wanted_alerts(db: Session, now: datetime) -> dict[str, dict[str, Any]]:
    """The "Orbit health" alerts for server errors that pile up (keys: server_errors:burst, server_errors:new:<id>)."""
    want: dict[str, dict[str, Any]] = {}
    since = now - max(BURST_WINDOW, NEW_WINDOW)
    rows = list(db.scalars(select(ServerError).where(ServerError.last_seen >= since)))
    burst = sum(recent_count(r, now - BURST_WINDOW) for r in rows)
    if burst > BURST_LIMIT:
        want["server_errors:burst"] = dict(
            severity="warning",
            title=f"Orbit server: {burst} errors in the last 15 minutes",
            summary=(
                "Orbit's server is hitting many errors. Open Admin > Server errors to see which ones and since when."
            ),
            detail={"errors": burst, "minutes": int(BURST_WINDOW.total_seconds() // 60)},
        )
    for r in rows:
        if r.status != "open" or as_utc(r.first_seen) < now - NEW_WINDOW:
            continue
        n = recent_count(r, now - NEW_WINDOW)
        if n >= NEW_LIMIT:
            want[f"server_errors:new:{r.id}"] = dict(
                severity="warning",
                title=f"New Orbit server error, seen {n} times: {r.exc_type}"[:255],
                summary=f"{r.message[:300]} (in {r.location or 'unknown place'}). See Admin > Server errors."[:1000],
                detail={"type": r.exc_type, "path": r.path, "first_seen": as_utc(r.first_seen).isoformat()},
            )
    return want


def sync_alerts(db: Session, now: datetime) -> None:
    """Run by orbit_health.sync_alerts (inside its savepoint)."""
    from .alerts import _reconcile

    flush(db)
    _reconcile(db, RULE, wanted_alerts(db, now), reason="The server errors calmed down")


def seed_demo(db: Session) -> None:
    """Demo data: two kinds of errors, one of them resolved (so the page has something to show)."""
    if db.scalar(select(func.count()).select_from(ServerError)):
        return
    now = utcnow()
    db.add_all(
        [
            ServerError(
                fingerprint=fingerprint("KeyError", "'cpu'", "app/live.py:refresh"),
                source="log",
                exc_type="KeyError",
                message="live refresh failed: KeyError: 'cpu'",
                location="app/live.py:refresh",
                logger="orbit.live",
                traceback='Traceback (most recent call last):\n  File "/app/app/live.py", line 120, in refresh\n'
                "    cpu = item['cpu']\nKeyError: 'cpu'\n",
                count=3,
                first_seen=now - timedelta(hours=5),
                last_seen=now - timedelta(minutes=40),
                status="open",
                recent={},
            ),
            ServerError(
                fingerprint=fingerprint("TimeoutError", "Zabbix did not answer", "app/providers/zabbix.py:call"),
                source="request",
                exc_type="TimeoutError",
                message="Zabbix did not answer",
                location="app/providers/zabbix.py:call",
                method="GET",
                path="/api/devices",
                traceback='Traceback (most recent call last):\n  File "/app/app/providers/zabbix.py", line 88, '
                "in call\n"
                "TimeoutError: Zabbix did not answer\n",
                count=12,
                first_seen=now - timedelta(days=2),
                last_seen=now - timedelta(days=1),
                status="resolved",
                resolved_at=now - timedelta(hours=20),
                resolved_by="admin",
                recent={},
            ),
        ]
    )
    db.commit()
