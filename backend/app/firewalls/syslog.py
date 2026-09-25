"""Threats blocked in the last 24 h, counted from the firewall syslog files written by the `syslog` container
(infra/syslog/syslog-ng.conf): /var/log/orbit-syslog/fw-YYYY-MM-DD.log, one message per line, receive time
(ISO 8601) first. Both brands send key=value messages:

- FortiGate (FortiOS log message reference): devname="FGT-HO" devid="FG40FTK..." type="utm"
  subtype="ips"|"anomaly"|"virus" action="dropped"|"blocked"|"reset"|"clear_session"...
- Sophos SFOS ("Device standard format"): device_name="..." device_serial_id="X21..." (or device_id=...)
  log_type="IDP"|"ATP"|"Anti-Virus" log_subtype="Drop"|"Virus"...

A line is a *blocked threat* when (FortiGate) type=utm, subtype in THREAT_SUBTYPES and action is a
blocking action, or (Sophos) log_type is IDP/ATP with a Drop/Reset/Block subtype, or log_type is
Anti-Virus. The firewall is recognised by any of devname/devid/device_name/device_id/device_serial_id
matching its Orbit name, SNMP sysName or SNMP serial (VirtualBox NAT hides the sender IP).
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..timeutil import utcnow

KV_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)=(?:"((?:[^"\\]|\\.)*)"|(\S*))')
ID_KEYS = ("devname", "devid", "device_name", "device_id", "device_serial_id")
FGT_THREAT_SUBTYPES = {"ips", "anomaly", "virus"}
FGT_BLOCK_ACTIONS = {"blocked", "block", "dropped", "drop", "reset", "clear_session", "reset_client"}
SFOS_BLOCK_WORDS = ("drop", "reset", "block", "deny", "denied")
MAX_FILE_BYTES = 256 * 1024 * 1024  # read at most the last 256 MB of a day file


def parse_kv(line: str) -> dict[str, str]:
    return {m.group(1).lower(): (m.group(2) if m.group(2) is not None else m.group(3)) for m in KV_RE.finditer(line)}


def device_ids(kv: dict[str, str]) -> frozenset[str]:
    return frozenset(v.strip().lower() for k in ID_KEYS if (v := kv.get(k)) and v.strip())


def is_blocked_threat(kv: dict[str, str]) -> bool:
    if kv.get("type", "").lower() == "utm":
        return (
            kv.get("subtype", "").lower() in FGT_THREAT_SUBTYPES and kv.get("action", "").lower() in FGT_BLOCK_ACTIONS
        )
    log_type = kv.get("log_type", "").lower()
    if log_type in ("idp", "atp"):
        sub = kv.get("log_subtype", "").lower()
        return any(w in sub for w in SFOS_BLOCK_WORDS)
    return log_type in ("anti-virus", "antivirus")


def _received_at(line: str) -> datetime | None:
    head = line.split(" ", 1)[0]
    try:
        ts = datetime.fromisoformat(head)
    except ValueError:
        return None
    return ts if ts.tzinfo else None


@dataclass
class SyslogStats:
    seen: set[frozenset[str]] = field(default_factory=set)
    threats: Counter[frozenset[str]] = field(default_factory=Counter)

    def threats_for(self, ids: Iterable[str]) -> int | None:
        """Blocked threats for a firewall known by these ids; None when it sent nothing in the window."""
        wanted = {i.strip().lower() for i in ids if i and i.strip()}
        if not wanted or not any(s & wanted for s in self.seen):
            return None
        return sum(n for s, n in self.threats.items() if s & wanted)


def count_threats(directory: str, now: datetime | None = None, window: timedelta = timedelta(hours=24)) -> SyslogStats:
    now = now or utcnow()
    since = now - window
    stats = SyslogStats()
    # Day files are named by receive date; read the last 3 so any container time zone is covered.
    for day in range(3):
        path = os.path.join(directory, f"fw-{(now - timedelta(days=day)):%Y-%m-%d}.log")
        try:
            size = os.path.getsize(path)
            fh = open(path, encoding="utf-8", errors="replace")  # noqa: SIM115
        except OSError:
            continue
        with fh:
            if size > MAX_FILE_BYTES:
                fh.seek(size - MAX_FILE_BYTES)
                fh.readline()
            for line in fh:
                at = _received_at(line)
                if at is None or at < since or at > now + timedelta(minutes=5):
                    continue
                kv = parse_kv(line)
                ids = device_ids(kv)
                if not ids:
                    continue
                stats.seen.add(ids)
                if is_blocked_threat(kv):
                    stats.threats[ids] += 1
    return stats


class SyslogThreatCounter:
    """Caches count_threats() for `cache_seconds` (the files are re-read at most every 5 minutes)."""

    def __init__(self, directory: str, cache_seconds: float = 300.0) -> None:
        self.directory = directory
        self.cache_seconds = cache_seconds
        self._lock = threading.Lock()
        self._cached: tuple[float, SyslogStats] | None = None

    def stats(self) -> SyslogStats:
        with self._lock:
            if self._cached and time.monotonic() - self._cached[0] < self.cache_seconds:
                return self._cached[1]
        result = count_threats(self.directory) if os.path.isdir(self.directory) else SyslogStats()
        with self._lock:
            self._cached = (time.monotonic(), result)
        return result
