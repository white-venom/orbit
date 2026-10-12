"""Log intake on the Firewalls page (docs/security-review.md C6): what the syslog receiver and the SNMP trap receiver
took in over the last 24 hours, and what their limits dropped.

- **Syslog** (infra/syslog/syslog-ng.conf). Every 5 minutes syslog-ng writes its counters to
  <syslog_dir>/intake/syslog-ng-YYYY-MM-DD.log: "<receive time> Log statistics; processed='source(s_firewalls)=N',
  dropped='dst.file(d_daily#0,/var/log/...)=N', ...". The counters run from syslog-ng's start, so the window's numbers
  are the increases between samples (a smaller value than the sample before means a restart: counted from 0).
  `received` = source s_firewalls; `over_limit` = what reached d_over_limit (over the per-firewall or total rate
  limit: written nowhere); `dropped` = every other destination's "dropped" counter (a full queue).
- **SNMP traps** (infra/snmptraps/orbit-trap-limit.sh): <snmptrap_dir>/orbit-intake/traps-YYYY-MM-DDTHH.txt per UTC
  hour, lines "received N", "passed N", "size N", "rate N", "full N"; the window's hour files are added up.

Each part is None when its files are missing (that receiver isn't running, or demo mode). Everything here is read
from files other containers write, so it is parsed defensively: odd lines are skipped, numbers are capped, a file is
read only up to MAX_FILE_BYTES.
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from ..timeutil import utcnow

WINDOW = timedelta(hours=24)
MAX_FILE_BYTES = 16 * 1024 * 1024  # a day of counters is ~300 lines; anything bigger is read from its end
MAX_COUNT = 10**15
# One counter of a "Log statistics" line: type='name=value' (the name may contain commas, slashes and parentheses).
_COUNTER_RE = re.compile(r"([a-z_]+)='([^']*)=(\d{1,18})'")
_TRAP_LINE_RE = re.compile(r"^(received|passed|size|rate|full) (\d{1,18})$")
SOURCE = "s_firewalls"
OVER_LIMIT = "d_over_limit"


@dataclass
class SyslogIntake:
    received: int = 0
    over_limit: int = 0
    dropped: int = 0
    last_sample_at: datetime | None = None


@dataclass
class TrapIntake:
    received: int = 0
    passed: int = 0
    too_large: int = 0
    over_limit: int = 0
    log_full: int = 0


@dataclass
class LogIntake:
    syslog: SyslogIntake | None
    traps: TrapIntake | None
    window_hours: int = int(WINDOW.total_seconds() // 3600)


def _read_tail(path: str) -> list[str]:
    try:
        size = os.path.getsize(path)
        fh = open(path, encoding="utf-8", errors="replace")  # noqa: SIM115
    except OSError:
        return []
    with fh:
        if size > MAX_FILE_BYTES:
            fh.seek(size - MAX_FILE_BYTES)
            fh.readline()
        return fh.read().splitlines()


def _sample_time(line: str) -> datetime | None:
    try:
        ts = datetime.fromisoformat(line.split(" ", 1)[0])
    except ValueError:
        return None
    return ts.astimezone(UTC) if ts.tzinfo else None


Counters = dict[tuple[str, str], int]  # (group, counter name) -> value


def parse_stats_line(line: str) -> Counters | None:
    """The counters Orbit uses from one "Log statistics" line (None for any other line), by group: "received"
    (source s_firewalls), "over_limit" (what reached d_over_limit), "dropped" (a destination's driver, one per file)
    and "dropped_dest" (the destination level, used only when no driver-level counter is listed)."""
    if "Log statistics" not in line:
        return None
    out: Counters = {}
    for kind, name, value in _COUNTER_RE.findall(line):
        n = min(int(value), MAX_COUNT)
        if OVER_LIMIT in name:
            group = "over_limit" if kind == "processed" else None  # the sample's own drops are not intake drops
        elif kind == "processed" and SOURCE in name and name.startswith(("source(", "src.")):
            group = "received"
        elif kind == "dropped":
            group = "dropped_dest" if name.startswith(("destination(", "source(")) else "dropped"
        else:
            group = None
        if group is not None:
            out[(group, name)] = max(out.get((group, name), 0), n)
    return out


def _growth(samples: list[tuple[datetime, Counters]], since: datetime) -> Counters:
    """How much each counter grew after `since`. `samples` is in time order; the last sample at or before `since` is
    the base (a counter without one started inside the window: base 0). A value below the one before = syslog-ng
    restarted (counted from 0). A counter that goes away (an old day file closed) adds nothing more."""
    base: Counters = {}
    total: Counters = {}
    for at, counters in samples:
        if at <= since:
            base = dict(counters)
            continue
        for key, v in counters.items():
            b = base.get(key, 0)
            total[key] = total.get(key, 0) + (v - b if v >= b else v)
        base.update(counters)
    return total


def syslog_intake(directory: str, now: datetime | None = None) -> SyslogIntake | None:
    now = now or utcnow()
    since = now - WINDOW
    folder = os.path.join(directory, "intake")
    if not os.path.isdir(folder):
        return None
    samples: list[tuple[datetime, Counters]] = []
    for day in (2, 1, 0):  # the day before the window too, for the base sample (day files are by receive date)
        path = os.path.join(folder, f"syslog-ng-{(now - timedelta(days=day)):%Y-%m-%d}.log")
        for line in _read_tail(path):
            at = _sample_time(line)
            counters = parse_stats_line(line) if at is not None else None
            if at is not None and counters is not None and at <= now + timedelta(minutes=5):
                samples.append((at, counters))
    if not samples:
        return None
    samples.sort(key=lambda s: s[0])
    grown = _growth(samples, since)

    def group(name: str) -> list[int]:
        return [v for (g, _), v in grown.items() if g == name]

    # Two levels of one source / destination count the same messages: the larger, never the sum.
    received = max(group("received"), default=0)
    over = max(group("over_limit"), default=0)
    dropped = sum(group("dropped") or group("dropped_dest"))
    return SyslogIntake(received=received, over_limit=over, dropped=dropped, last_sample_at=samples[-1][0])


def trap_intake(directory: str, now: datetime | None = None) -> TrapIntake | None:
    now = now or utcnow()
    folder = os.path.join(directory, "orbit-intake")
    if not os.path.isdir(folder):
        return None
    out = TrapIntake()
    found = False
    hours = int(WINDOW.total_seconds() // 3600)
    for h in range(hours):
        path = os.path.join(folder, f"traps-{(now - timedelta(hours=h)):%Y-%m-%dT%H}.txt")
        lines = _read_tail(path)
        found = found or bool(lines)
        counts = dict.fromkeys(("received", "passed", "size", "rate", "full"), 0)
        for line in lines[:10]:
            m = _TRAP_LINE_RE.match(line.strip())
            if m:
                counts[m.group(1)] = min(int(m.group(2)), MAX_COUNT)
        out.received += counts["received"]
        out.passed += counts["passed"]
        out.too_large += counts["size"]
        out.over_limit += counts["rate"]
        out.log_full += counts["full"]
    return out if found else None


class IntakeReader:
    """log_intake() for the Firewalls page, cached for `cache_seconds` (the counters change every 5 minutes)."""

    def __init__(self, syslog_dir: str, snmptrap_dir: str, cache_seconds: float = 60.0) -> None:
        self.syslog_dir = syslog_dir
        self.snmptrap_dir = snmptrap_dir
        self.cache_seconds = cache_seconds
        self._lock = threading.Lock()
        self._cached: tuple[float, LogIntake | None] | None = None

    def read(self) -> LogIntake | None:
        with self._lock:
            if self._cached and time.monotonic() - self._cached[0] < self.cache_seconds:
                return self._cached[1]
        now = utcnow()
        syslog = syslog_intake(self.syslog_dir, now) if self.syslog_dir else None
        traps = trap_intake(self.snmptrap_dir, now) if self.snmptrap_dir else None
        result = LogIntake(syslog=syslog, traps=traps) if syslog or traps else None
        with self._lock:
            self._cached = (time.monotonic(), result)
        return result


_readers: dict[tuple[str, str], IntakeReader] = {}
_readers_lock = threading.Lock()


def reader_for(syslog_dir: str, snmptrap_dir: str) -> IntakeReader:
    with _readers_lock:
        key = (syslog_dir, snmptrap_dir)
        if key not in _readers:
            _readers[key] = IntakeReader(syslog_dir, snmptrap_dir)
        return _readers[key]
