"""Data used per site (website / service), per device and IST day, from the firewalls' traffic logs (syslog).

Why the firewall and not the agent: the firewall sees every connection of every device (agentless ones too) with
exact byte counts, and usually the host name (SNI / HTTP Host) of the site. The agent could only get per-site bytes
with an always-on packet or ETW capture on each PC (decision 2026-09-28, docs/project/DECISIONS.md).

Input: the syslog container (infra/syslog/syslog-ng.conf) writes traffic and web filter messages to
/var/log/orbit-syslog/usage/usage-YYYY-MM-DD.log (older configs: everything to fw-YYYY-MM-DD.log), one message per
line, receive time (ISO 8601) first. `SiteUsageReader` reads the new part of these files every 5 minutes (file
offsets in `syslog_cursors`, committed together with the counts, so a restart never counts a line twice; a
replaced or truncated file starts again at 0). Bounded: lines over 8 KB are skipped, at most 256 MB per run, at
most MAX_KEYS sites per run (the rest go to "(other)"), and the lookup tables are LRU-limited.

Formats (both brands send key=value lines):

- FortiGate, FortiOS log message reference ("default" syslog format):
  https://docs.fortinet.com/document/fortigate/7.0.0/fortios-log-message-reference/357866/log-message-fields
  - traffic: type="traffic" subtype="forward" srcip dstip sessionid action sentbyte rcvdbyte [sentdelta rcvddelta]
    [hostname] [app appcat] duration. logid 0000000013 = session closed (totals), 0000000020 = interim log of a
    long session (every ~2 min) whose sentdelta / rcvddelta hold the bytes since the previous log:
    https://community.fortinet.com/t5/FortiGate/Technical-Tip-Notes-on-Traffic-log-generation-and-logging/ta-p/189711
    https://docs.fortinet.com/document/fortianalyzer/6.2.0/new-features/902615/fortiview-long-lived-session-handling
    With deltas Orbit adds the deltas; without them it subtracts what it already counted for that sessionid.
    action="deny"/"start" lines carry no bytes and are skipped.
  - web filter: type="utm" subtype="webfilter" sessionid srcip dstip hostname url catdesc action sentbyte rcvdbyte.
- Sophos Firewall (SFOS), syslog guide https://docs.sophos.com/nsg/sophos-firewall/21.0/syslog/index.html
  and real samples in https://github.com/elastic/integrations/tree/main/packages/sophos/data_stream/xg/_dev/test/pipeline
  - firewall: log_type="Firewall" log_component="Firewall Rule" log_subtype="Allowed" src_ip dst_ip; bytes as
    sent_bytes / recv_bytes (Device standard format) or bytes_sent / bytes_received (newer format, where
    con_event="Start" has no bytes and con_event="Stop" has the totals of connection con_id).
  - web filter: log_type="Content Filtering" log_component="HTTP" src_ip dst_ip domain url category |
    http_category, bytes, con_id.

Bytes come from the traffic (firewall) logs. Web filter logs name the site of a connection (same session / con_id,
else the same source + destination IP); they are counted as bytes only for a firewall that sends no traffic logs,
so nothing is counted twice. Direction: sent = upload (tx), received = download (rx), seen from the device.

Site = the registrable domain of the host name (rr3---sn-abc.googlevideo.com -> googlevideo.com, www.nseindia.com
-> nseindia.com, a.b.example.co.in -> example.co.in), else the destination IP, and "(internal)" for private
destinations without a name. Only connections FROM private addresses count (outbound use of the office's devices).
Sources are matched to devices by their current IPs (Device.ips / primary_ip); an IP two devices share is given
to the one in the reporting firewall's branch. Unknown IPs are kept under the IP (device_id 0).
Bytes are counted on the IST day the log line arrived (a long session is counted when it ends, or per interim log).
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .firewalls.syslog import parse_kv
from .market_hours import IST
from .models import Device, Firewall, SiteUsage, SyslogCursor
from .timeutil import utcnow

KEEP_DAYS = 90
MAX_LINE = 8192
MAX_BYTES_PER_RUN = 256 * 1024 * 1024
MAX_KEYS = 200_000
LRU_SIZE = 50_000
READ_DAYS = 3  # today and the two days before (file names use the container's date)
MAX_SITES_PER_SOURCE_DAY = 100  # older days are compacted: the rest become "(other)"
MAX_BYTES_PER_LINE = 10**13  # 10 TB: anything bigger is a broken value
INTERNAL = "(internal)"
OTHER = "(other)"
UNKNOWN = "(unknown)"

# Application names that say nothing about the site.
GENERIC_APPS = frozenset(
    {
        "",
        "http",
        "https",
        "http.browser",
        "https.browser",
        "ssl",
        "ssl_tls",
        "tls",
        "tcp",
        "udp",
        "dns",
        "quic",
        "unknown",
        "unknown-tcp",
        "unknown-udp",
        "unknown application",
        "general tcp",
        "general udp",
    }
)
GENERIC_CATEGORIES = frozenset({"", "unscanned", "unknown", "none", "unknown application"})
FGT_NO_BYTES_ACTIONS = frozenset({"deny", "blocked", "block", "dropped", "drop", "ip-conn", "start", "reject"})

_INTERNAL_NETS = [
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "224.0.0.0/4",
        "0.0.0.0/8",
        "255.255.255.255/32",
        "fc00::/7",
        "fe80::/10",
        "::1/128",
        "ff00::/8",
    )
]

# Two-label public suffixes (ICANN part of the Public Suffix List) common in Indian office traffic. The rest of
# the world is treated as "one label" suffixes (.com, .in, .net ...), which covers almost all traffic.
MULTI_SUFFIXES = frozenset(
    {
        "co.in", "net.in", "org.in", "gov.in", "ac.in", "edu.in", "res.in", "nic.in", "firm.in", "gen.in",
        "ind.in", "mil.in", "co.uk", "org.uk", "ac.uk", "gov.uk", "ltd.uk", "plc.uk", "me.uk", "net.uk",
        "com.au", "net.au", "org.au", "edu.au", "gov.au", "co.jp", "ne.jp", "or.jp", "ac.jp", "go.jp",
        "com.sg", "edu.sg", "gov.sg", "net.sg", "org.sg", "com.cn", "net.cn", "org.cn", "gov.cn", "com.hk",
        "com.tw", "com.my", "com.br", "com.mx", "com.ar", "com.tr", "com.sa", "com.pk", "com.bd", "com.np",
        "com.lk", "com.ng", "com.eg", "co.za", "co.nz", "co.kr", "or.kr", "co.id", "co.th", "com.ph",
        "com.vn", "com.ua", "co.il", "ac.il", "com.qa", "com.kw", "com.om", "co.ae", "gov.ae",
    }
)  # fmt: skip
HOST_RE = re.compile(r"^[a-z0-9_]([a-z0-9_-]{0,62})(\.[a-z0-9_]([a-z0-9_-]{0,62}))*$")


# ---- Small helpers --------------------------------------------------------------------------------------------


def _ip(value: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not value:
        return None
    try:
        return ipaddress.ip_address(value.strip().strip('"').split("%", 1)[0])
    except ValueError:
        return None


def is_internal(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(addr.version == n.version and addr in n for n in _INTERNAL_NETS)


def site_from_host(raw: str | None) -> str | None:
    """The site of a host name or URL: its registrable domain, or the IP itself. None when unusable."""
    if not raw:
        return None
    h = raw.strip().strip('"').lower()
    h = re.sub(r"^[a-z][a-z0-9+.-]*://", "", h)  # FortiGate sometimes logs hostname="http://www.x.com"
    h = h.split("/", 1)[0].split("?", 1)[0].rsplit("@", 1)[-1]
    if h.startswith("["):  # [IPv6]:port
        h = h[1:].split("]", 1)[0]
    elif h.count(":") == 1:
        h = h.split(":", 1)[0]
    h = h.rstrip(".")
    if not h or len(h) > 253:
        return None
    addr = _ip(h)
    if addr is not None:
        return str(addr)
    if not HOST_RE.match(h):
        return None
    labels = h.split(".")
    if len(labels) >= 3 and ".".join(labels[-2:]) in MULTI_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _num(value: str | None) -> int:
    try:
        n = int(str(value).strip().strip('"'))
    except (TypeError, ValueError):
        return 0
    return n if 0 <= n <= MAX_BYTES_PER_LINE else 0


def _clean(value: str | None, limit: int = 80) -> str | None:
    v = (value or "").strip().strip('"').replace("\x00", "")
    return v[:limit] or None


def _app(value: str | None) -> str | None:
    v = _clean(value)
    return None if v is None or v.lower() in GENERIC_APPS else v


def _category(value: str | None) -> str | None:
    v = _clean(value)
    return None if v is None or v.lower() in GENERIC_CATEGORIES else v


def received_at(line: str) -> datetime | None:
    head = line.split(" ", 1)[0]
    try:
        ts = datetime.fromisoformat(head)
    except ValueError:
        return None
    return ts if ts.tzinfo else None


# ---- Parsing one line -------------------------------------------------------------------------------------------


@dataclass(slots=True)
class LogEvent:
    kind: str  # "traffic" (bytes of a connection) | "web" (a web filter log: names the site)
    fw: str  # firewall name as written (devname / device_name / serial)
    at: datetime
    src: str
    dst: str
    host: str | None  # host name / domain / URL from this line
    app: str | None
    category: str | None
    tx: int  # upload (sent by the device)
    rx: int  # download (received by the device)
    ends: bool  # a finished connection (or web request): counts as one session
    conn: str | None  # FortiGate sessionid / Sophos con_id
    cumulative: bool  # tx/rx are running totals of the connection


def _url_host(url: str | None) -> str | None:
    if not url:
        return None
    u = url.strip().strip('"')
    return u if "://" in u else None


def parse_fortigate(kv: dict[str, str], at: datetime) -> LogEvent | None:
    fw = kv.get("devname") or kv.get("devid") or ""
    t, st = kv.get("type", "").lower(), kv.get("subtype", "").lower()
    src, dst = kv.get("srcip", ""), kv.get("dstip", "")
    if t == "traffic":
        if st != "forward":
            return None
        if kv.get("action", "").lower() in FGT_NO_BYTES_ACTIONS:
            return None
        interim = kv.get("logid", "").strip('"').endswith("20")  # 0000000020 = interim (statistics) log
        deltas = "sentdelta" in kv or "rcvddelta" in kv
        tx = _num(kv.get("sentdelta") if deltas else kv.get("sentbyte"))
        rx = _num(kv.get("rcvddelta") if deltas else kv.get("rcvdbyte"))
        return LogEvent(
            kind="traffic",
            fw=fw,
            at=at,
            src=src,
            dst=dst,
            host=kv.get("hostname") or kv.get("dstname") or None,
            app=_app(kv.get("app")),
            category=_category(kv.get("appcat")),
            tx=tx,
            rx=rx,
            ends=not interim,
            conn=kv.get("sessionid") or None,
            cumulative=not deltas,
        )
    if t == "utm" and st == "webfilter":
        blocked = kv.get("action", "").lower() in ("blocked", "block")
        return LogEvent(
            kind="web",
            fw=fw,
            at=at,
            src=src,
            dst=dst,
            host=kv.get("hostname") or _url_host(kv.get("url")),
            app=None,
            category=_category(kv.get("catdesc")),
            tx=0 if blocked else _num(kv.get("sentbyte")),
            rx=0 if blocked else _num(kv.get("rcvdbyte")),
            ends=not blocked,
            conn=kv.get("sessionid") or None,
            cumulative=False,
        )
    return None


def parse_sophos(kv: dict[str, str], at: datetime) -> LogEvent | None:
    fw = kv.get("device_name") or kv.get("device_serial_id") or kv.get("device_id") or ""
    lt, sub = kv.get("log_type", "").lower(), kv.get("log_subtype", "").lower()
    comp = kv.get("log_component", "").lower()
    src, dst = kv.get("src_ip", ""), kv.get("dst_ip", "")
    tx = _num(kv.get("bytes_sent") or kv.get("sent_bytes"))
    rx = _num(kv.get("bytes_received") or kv.get("recv_bytes"))
    conn = kv.get("con_id") or None
    if lt == "firewall":
        if comp not in ("firewall rule", "") or sub != "allowed":
            return None
        event = kv.get("con_event", "").lower()
        if event == "start":
            return None  # the newer format logs the start without bytes and the totals at "Stop"
        return LogEvent(
            kind="traffic",
            fw=fw,
            at=at,
            src=src,
            dst=dst,
            host=kv.get("domain") or None,
            app=_app(kv.get("app_name") or kv.get("application")),
            category=_category(kv.get("app_category") or kv.get("application_category")),
            tx=tx,
            rx=rx,
            ends=event in ("", "stop"),
            conn=conn,
            cumulative=event in ("interim", "stop"),
        )
    if lt == "content filtering" and comp == "http":
        blocked = sub in ("denied", "blocked")
        return LogEvent(
            kind="web",
            fw=fw,
            at=at,
            src=src,
            dst=dst,
            host=kv.get("domain") or _url_host(kv.get("url")),
            app=None,
            category=_category(kv.get("http_category") or kv.get("category")),
            tx=0 if blocked else tx,
            rx=0 if blocked else rx,
            ends=not blocked,
            conn=conn,
            cumulative=False,
        )
    return None


def parse_line(line: str, at: datetime | None = None) -> LogEvent | None:
    """A usage event from one syslog file line, or None (another kind of log, or not parseable)."""
    at = at or received_at(line)
    if at is None:
        return None
    kv = parse_kv(line)
    if "log_type" in kv:
        return parse_sophos(kv, at)
    if "type" in kv and ("devname" in kv or "devid" in kv):
        return parse_fortigate(kv, at)
    return None


# ---- Aggregation -----------------------------------------------------------------------------------------------


class Lru(OrderedDict[Any, Any]):
    def __init__(self, size: int) -> None:
        super().__init__()
        self.size = size

    def put(self, key: Any, value: Any) -> None:
        self[key] = value
        self.move_to_end(key)
        while len(self) > self.size:
            self.popitem(last=False)


@dataclass
class Agg:
    rx: int = 0
    tx: int = 0
    sessions: int = 0
    app: str | None = None
    category: str | None = None

    def add(self, rx: int, tx: int, sessions: int, app: str | None, category: str | None) -> None:
        self.rx += rx
        self.tx += tx
        self.sessions += sessions
        self.app = app or self.app
        self.category = category or self.category


AggKey = tuple[str, date, str, str]  # firewall, IST day, source IP, site


class SiteAggregator:
    """Adds parsed events into (firewall, day, source IP, site) totals. The name lookups (connection -> site from
    web filter logs) live across runs; `begin` / `finish` wrap one run."""

    def __init__(self, max_keys: int = MAX_KEYS, lru_size: int = LRU_SIZE) -> None:
        self.max_keys = max_keys
        self.conn_site: Lru = Lru(lru_size)  # (fw, conn) -> (site, category)
        self.pair_site: Lru = Lru(lru_size)  # (fw, src, dst) -> (site, category)
        self.counted: Lru = Lru(lru_size)  # (fw, conn) -> (tx, rx) already counted of a running connection
        self.traffic_fws: set[str] = set()  # firewalls that send traffic logs (their web logs only name sites)
        self.begin()

    def begin(self) -> None:
        self.traffic: dict[AggKey, Agg] = {}
        self.web: dict[AggKey, Agg] = {}

    def _key(self, table: dict[AggKey, Agg], fw: str, at: datetime, src: str, site: str) -> AggKey:
        key = (fw, at.astimezone(IST).date(), src, site)
        if key not in table and len(table) >= self.max_keys:
            key = (fw, key[1], src, OTHER)
        return key

    def add(self, ev: LogEvent) -> bool:
        src_addr, dst_addr = _ip(ev.src), _ip(ev.dst)
        if src_addr is None or not is_internal(src_addr):
            return False  # only outbound use of the office's own devices
        src = str(src_addr)
        dst = str(dst_addr) if dst_addr is not None else ""
        fw = (ev.fw or "").strip().strip('"')[:120]
        fwk = fw.lower()
        named = site_from_host(ev.host)
        if ev.kind == "web":
            if named:
                if ev.conn:
                    self.conn_site.put((fwk, ev.conn), (named, ev.category))
                self.pair_site.put((fwk, src, dst), (named, ev.category))
            site = named or self._fallback_site(dst_addr)
            if ev.tx or ev.rx or ev.ends:
                a = self.web.setdefault(self._key(self.web, fw, ev.at, src, site), Agg())
                a.add(ev.rx, ev.tx, 1 if ev.ends else 0, None, ev.category)
            return True

        self.traffic_fws.add(fwk)
        tx, rx = ev.tx, ev.rx
        if ev.cumulative and ev.conn:
            ck = (fwk, ev.conn)
            prev = self.counted.get(ck)
            if prev is not None and tx >= prev[0] and rx >= prev[1]:
                tx, rx = tx - prev[0], rx - prev[1]
            if ev.ends:
                self.counted.pop(ck, None)
            else:
                self.counted.put(ck, (ev.tx, ev.rx))
        category = ev.category
        site = named
        if site is None:
            hit = (self.conn_site.get((fwk, ev.conn)) if ev.conn else None) or self.pair_site.get((fwk, src, dst))
            if hit is not None:
                site, category = hit[0], hit[1] or category
        site = site or self._fallback_site(dst_addr)
        a = self.traffic.setdefault(self._key(self.traffic, fw, ev.at, src, site), Agg())
        a.add(rx, tx, 1 if ev.ends else 0, ev.app, category)
        return True

    @staticmethod
    def _fallback_site(dst: ipaddress.IPv4Address | ipaddress.IPv6Address | None) -> str:
        if dst is None:
            return UNKNOWN
        return INTERNAL if is_internal(dst) else str(dst)

    def finish(self) -> dict[AggKey, Agg]:
        """Traffic totals, plus web filter totals of firewalls that sent no traffic logs."""
        out = dict(self.traffic)
        for key, a in self.web.items():
            if key[0].lower() in self.traffic_fws:
                continue
            cur = out.get(key)
            if cur is None:
                out[key] = a
            else:
                cur.add(a.rx, a.tx, a.sessions, a.app, a.category)
        self.begin()
        return out


# ---- Source IP -> device ---------------------------------------------------------------------------------------


class DeviceIndex:
    def __init__(self, db: Session) -> None:
        self.by_ip: dict[str, list[Device]] = {}
        for d in db.scalars(select(Device).where(Device.state != "retired")).all():
            ips = {d.primary_ip} | {str(e.get("ip")) for e in d.ips or [] if isinstance(e, dict)}
            for ip in ips:
                addr = _ip(ip)
                if addr is not None:
                    self.by_ip.setdefault(str(addr), []).append(d)
        self.fw_branch: dict[str, int | None] = {
            f.name.strip().lower(): f.branch_id for f in db.scalars(select(Firewall)).all()
        }

    def device_for(self, ip: str, fw: str) -> int:
        cands = self.by_ip.get(ip) or []
        if not cands:
            return 0
        if len(cands) > 1:
            branch = self.fw_branch.get(fw.strip().lower())
            local = [d for d in cands if branch is not None and d.room is not None and d.room.branch_id == branch]
            cands = local or cands
            # Prefer the agent's own report over an RDP-only / scan record, then the most recently seen.
            cands = sorted(
                cands,
                key=lambda d: (d.discovered_by != "agent", -(d.last_seen_at.timestamp() if d.last_seen_at else 0)),
            )
        return cands[0].id


def write_aggregates(db: Session, aggs: dict[AggKey, Agg], index: DeviceIndex, now: datetime) -> int:
    """Add the totals into site_usage (increments). Returns the number of rows touched."""
    merged: dict[tuple[date, str, int, str], tuple[str, Agg]] = {}
    for (fw, day, src, site), a in aggs.items():
        key = (day, src, index.device_for(src, fw), site[:255])
        cur = merged.get(key)
        if cur is None:
            merged[key] = (fw, Agg(a.rx, a.tx, a.sessions, a.app, a.category))
        else:
            cur[1].add(a.rx, a.tx, a.sessions, a.app, a.category)
    if not merged:
        return 0
    days = sorted({k[0] for k in merged})
    srcs = sorted({k[1] for k in merged})
    existing: dict[tuple[date, str, int, str], SiteUsage] = {}
    for i in range(0, len(srcs), 500):
        for r in db.scalars(
            select(SiteUsage).where(SiteUsage.day.in_(days), SiteUsage.src_ip.in_(srcs[i : i + 500]))
        ).all():
            existing[(r.day, r.src_ip, r.device_id, r.site)] = r
    for key, (fw, a) in merged.items():
        row = existing.get(key)
        if row is None:
            row = SiteUsage(
                day=key[0], src_ip=key[1], device_id=key[2], site=key[3], rx_bytes=0, tx_bytes=0, sessions=0
            )
            db.add(row)
        row.rx_bytes = int(row.rx_bytes or 0) + a.rx
        row.tx_bytes = int(row.tx_bytes or 0) + a.tx
        row.sessions = int(row.sessions or 0) + a.sessions
        row.app = a.app or row.app
        row.category = a.category or row.category
        row.firewall = fw or row.firewall
        row.updated_at = now
    return len(merged)


# ---- Reading the syslog files -------------------------------------------------------------------------------------


@dataclass
class ReadResult:
    files: int = 0
    lines: int = 0
    events: int = 0
    errors: int = 0  # lines without a receive time (not written by Orbit's syslog-ng)
    too_long: int = 0
    rows: int = 0
    bytes_read: int = 0


@dataclass
class _FileRead:
    lines: list[str] = field(default_factory=list)
    new_offset: int = 0
    too_long: int = 0
    consumed: int = 0


def read_new_lines(path: str, offset: int, budget: int, max_line: int = MAX_LINE) -> _FileRead:
    """Complete lines from `offset`, at most `budget` bytes. A line without its newline yet (still being written)
    is left for the next run; a line longer than max_line is skipped whole."""
    out = _FileRead(new_offset=offset)
    pos = offset
    with open(path, "rb") as fh:
        fh.seek(offset)
        while out.consumed < budget:
            raw = fh.readline(max_line + 1)
            if not raw:
                break
            if not raw.endswith(b"\n"):
                if len(raw) <= max_line:
                    break  # partial last line: wait for the rest
                skipped = len(raw)
                while True:  # skip the rest of the overlong line
                    more = fh.readline(65536)
                    skipped += len(more)
                    if not more or more.endswith(b"\n"):
                        break
                out.too_long += 1
                pos += skipped
                out.consumed += skipped
                continue
            pos += len(raw)
            out.consumed += len(raw)
            out.lines.append(raw.decode("utf-8", "replace"))
    out.new_offset = pos
    return out


def _file_day(name: str) -> date | None:
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})\.log$", name)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


class SiteUsageReader:
    def __init__(
        self,
        directory: str,
        *,
        max_bytes: int = MAX_BYTES_PER_RUN,
        max_line: int = MAX_LINE,
        aggregator: SiteAggregator | None = None,
    ) -> None:
        self.directory = directory
        self.max_bytes = max_bytes
        self.max_line = max_line
        self.agg = aggregator or SiteAggregator()

    def available(self) -> bool:
        return bool(self.directory) and os.path.isdir(self.directory)

    def files(self, today: date) -> list[str]:
        """Relative paths of the files to read, oldest first."""
        want = {today - timedelta(days=i) for i in range(READ_DAYS)}
        out: list[tuple[date, str]] = []
        for sub, prefix in (("usage", "usage-"), ("", "fw-")):
            folder = os.path.join(self.directory, sub) if sub else self.directory
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for n in names:
                d = _file_day(n)
                if n.startswith(prefix) and d in want:
                    out.append((d, f"{sub}/{n}" if sub else n))
        return [p for _, p in sorted(out)]

    def run(self, db: Session, now: datetime | None = None) -> ReadResult:
        now = now or utcnow()
        res = ReadResult()
        if not self.available():
            return res
        cursors = {c.path: c for c in db.scalars(select(SyslogCursor)).all()}
        budget = self.max_bytes
        self.agg.begin()
        for rel in self.files(now.astimezone(IST).date()):
            if budget <= 0:
                break
            path = os.path.join(self.directory, rel)
            try:
                st = os.stat(path)
            except OSError:
                continue
            inode = str(st.st_ino)
            cur = cursors.get(rel)
            offset = cur.byte_offset if cur is not None and cur.inode == inode else 0
            if offset > st.st_size:
                offset = 0  # truncated / replaced: start again
            if offset == st.st_size:
                continue
            try:
                chunk = read_new_lines(path, offset, budget, self.max_line)
            except OSError:
                continue
            res.files += 1
            res.too_long += chunk.too_long
            res.bytes_read += chunk.consumed
            budget -= chunk.consumed
            for line in chunk.lines:
                res.lines += 1
                at = received_at(line)
                if at is None:
                    res.errors += 1
                    continue
                ev = parse_line(line, at)
                if ev is not None and self.agg.add(ev):
                    res.events += 1
            if cur is None:
                cur = SyslogCursor(path=rel[:255])
                db.add(cur)
                cursors[rel] = cur
            cur.inode, cur.byte_offset, cur.updated_at = inode, chunk.new_offset, now
        res.rows = write_aggregates(db, self.agg.finish(), DeviceIndex(db), now)
        # Cursors of files that are no longer read.
        keep = set(self.files(now.astimezone(IST).date()))
        for rel, c in cursors.items():
            if rel not in keep and c.id is not None:
                db.delete(c)
        db.commit()
        return res


# ---- Retention -------------------------------------------------------------------------------------------------


def compact(db: Session, day: date, keep: int = MAX_SITES_PER_SOURCE_DAY) -> int:
    """Keep the `keep - 1` biggest sites per source on a finished day; merge the rest into "(other)"."""
    groups = db.execute(
        select(SiteUsage.device_id, SiteUsage.src_ip)
        .where(SiteUsage.day == day)
        .group_by(SiteUsage.device_id, SiteUsage.src_ip)
        .having(func.count() > keep)
    ).all()
    merged = 0
    for device_id, src_ip in groups:
        rows = list(
            db.scalars(
                select(SiteUsage).where(
                    SiteUsage.day == day, SiteUsage.device_id == device_id, SiteUsage.src_ip == src_ip
                )
            ).all()
        )
        rows.sort(key=lambda r: (r.site == OTHER, -(int(r.rx_bytes) + int(r.tx_bytes))))
        other = next((r for r in rows if r.site == OTHER), None)
        extra = [r for r in rows[keep - 1 :] if r.site != OTHER]
        if not extra:
            continue
        if other is None:
            other = SiteUsage(
                day=day, device_id=device_id, src_ip=src_ip, site=OTHER, rx_bytes=0, tx_bytes=0, sessions=0
            )
            db.add(other)
        for r in extra:
            other.rx_bytes = int(other.rx_bytes or 0) + int(r.rx_bytes)
            other.tx_bytes = int(other.tx_bytes or 0) + int(r.tx_bytes)
            other.sessions = int(other.sessions or 0) + int(r.sessions)
            db.delete(r)
            merged += 1
        other.updated_at = utcnow()
    return merged


def maintain(db: Session, now: datetime | None = None) -> None:
    """Daily: drop rows older than KEEP_DAYS and compact the last few finished days."""
    today = (now or utcnow()).astimezone(IST).date()
    db.execute(delete(SiteUsage).where(SiteUsage.day < today - timedelta(days=KEEP_DAYS)))
    for back in range(1, 4):
        compact(db, today - timedelta(days=back))
    db.commit()


# ---- Rows for the API (stored rows, or demo numbers) ---------------------------------------------------------------


@dataclass(frozen=True)
class SiteRow:
    device_id: int  # 0 = no known device
    src_ip: str
    day: date
    site: str
    app: str | None
    category: str | None
    rx: int
    tx: int
    sessions: int


def db_site_rows(
    db: Session, device_ids: list[int] | None, first: date, last: date, by_day: bool = True
) -> list[SiteRow]:
    """device_ids None = every row (also unknown sources). by_day False: one row per source and site for the whole
    range, added up in the database (`day` is then the newest day with data): the fleet view needs no days, and a
    month of firewall logs is over a hundred thousand rows."""
    u = SiteUsage
    if by_day:
        q = select(u.device_id, u.src_ip, u.day, u.site, u.app, u.category, u.rx_bytes, u.tx_bytes, u.sessions)
    else:
        q = select(
            u.device_id,
            u.src_ip,
            func.max(u.day),
            u.site,
            func.max(u.app),
            func.max(u.category),
            func.sum(u.rx_bytes),
            func.sum(u.tx_bytes),
            func.sum(u.sessions),
        ).group_by(u.device_id, u.src_ip, u.site)
    q = q.where(u.day >= first, u.day <= last)
    if device_ids is None:
        parts = [q]
    else:
        parts = [q.where(u.device_id.in_(device_ids[i : i + 500])) for i in range(0, len(device_ids), 500)]
    out: list[SiteRow] = []
    for part in parts:
        out.extend(
            SiteRow(dev, ip, day, site, app, cat, int(rx or 0), int(tx or 0), int(n or 0))
            for dev, ip, day, site, app, cat, rx, tx, n in db.execute(part).tuples()
        )
    return out


def has_firewall_data(db: Session) -> bool:
    return db.scalar(select(SiteUsage.id).limit(1)) is not None


def last_log_at(db: Session) -> datetime | None:
    return db.scalar(select(func.max(SiteUsage.updated_at)))


# Demo: typical office traffic. (site, app, category, weight, upload share)
DEMO_SITES: list[tuple[str, str | None, str, float, float]] = [
    ("microsoft.com", "Windows Update", "Information Technology", 3.0, 0.02),
    ("office.com", "Microsoft 365", "Business", 2.0, 0.25),
    ("google.com", "Google Services", "Search Engines and Portals", 1.5, 0.08),
    ("gstatic.com", None, "Content Delivery", 0.8, 0.02),
    ("nseindia.com", None, "Finance and Banking", 1.2, 0.03),
    ("bseindia.com", None, "Finance and Banking", 0.8, 0.03),
    ("mcxindia.com", None, "Finance and Banking", 0.5, 0.03),
    ("moneycontrol.com", None, "News and Media", 1.0, 0.02),
    ("tradingview.com", "TradingView", "Finance and Banking", 1.0, 0.05),
    ("whatsapp.net", "WhatsApp", "Instant Messaging", 0.9, 0.35),
    ("indiatimes.com", None, "News and Media", 0.6, 0.02),
    ("googlevideo.com", "YouTube", "Streaming Media and Download", 1.5, 0.01),
    ("cricbuzz.com", None, "Sports", 0.3, 0.02),
    ("anydesk.com", "AnyDesk", "Remote Access", 0.2, 0.4),
    (INTERNAL, None, "Internal", 1.0, 0.3),
]
DEMO_UNKNOWN_SOURCES = ("192.168.5.180", "192.168.5.203")
_DEMO_GUEST_SITES: list[tuple[str, str | None, str, float, float]] = [
    ("googlevideo.com", "YouTube", "Streaming Media and Download", 0.7, 0.01),
    ("whatsapp.net", "WhatsApp", "Instant Messaging", 0.12, 0.4),
    ("google.com", "Google Services", "Search Engines and Portals", 0.1, 0.08),
    ("cricbuzz.com", None, "Sports", 0.08, 0.02),
]
_DEMO_WEB_SHARE = 0.7  # part of the office card's download that goes through the firewall


def _hf(*parts: object) -> float:
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(h[:6], "big") / float(1 << 48)


def _demo_source_day(key: str, day: date, budget: float) -> list[tuple[str, str | None, str, int, int, int]]:
    """(site, app, category, rx, tx, sessions) for one source and day, sharing `budget` download bytes."""
    heavy_video = _hf(key, "video") < 0.15
    picks = []
    for site, app, cat, weight, up in DEMO_SITES:
        if _hf(key, site, "uses") > 0.75 and site not in ("microsoft.com", "google.com"):
            continue  # not every PC uses every site
        w = weight * (0.3 + _hf(key, site, day))
        if site == "googlevideo.com" and heavy_video:
            w *= 8
        picks.append((site, app, cat, w, up))
    total_w = sum(p[3] for p in picks) or 1.0
    out = []
    for site, app, cat, w, up in picks:
        rx = int(budget * w / total_w)
        tx = int(rx * up)
        sessions = max(1, int(rx / (350_000 + 2_000_000 * _hf(key, site, "sz"))))
        out.append((site, app, cat, rx, tx, sessions))
    return out


def demo_site_rows(
    db: Session, devices: list[Device], first: date, last: date, include_unknown: bool, now: datetime
) -> list[SiteRow]:
    from .data_usage import NetLookup, demo_rows

    out: list[SiteRow] = []
    nets = NetLookup.load(db)
    for r in demo_rows(devices, nets, first, last, now):
        if r.purpose in ("trading", "management"):
            continue  # the trading LAN has no internet
        by_id = r.device_id
        budget = r.rx * _DEMO_WEB_SHARE
        for site, app, cat, rx, tx, n in _demo_source_day(f"{by_id}:{r.interface}", r.day, budget):
            out.append(SiteRow(by_id, r.ip or "", r.day, site, app, cat, rx, tx, n))
    if include_unknown:
        today = now.astimezone(IST).date()
        for ip in DEMO_UNKNOWN_SOURCES:
            for day in iter_days(first, min(last, today)):
                # Phones / laptops on the office Wi-Fi without the agent: mostly video and chat.
                budget = (1.5e9 + _hf(ip, day) * 3e9) * (0.3 if day.weekday() >= 5 else 1.0)
                if day == today:
                    budget *= 0.5
                for site, app, cat, share, up in _DEMO_GUEST_SITES:
                    rx = int(budget * share * (0.8 + 0.4 * _hf(ip, site, day)))
                    out.append(SiteRow(0, ip, day, site, app, cat, rx, int(rx * up), max(1, rx // 2_000_000)))
    return out


def site_rows(
    db: Session,
    demo: bool,
    devices: list[Device],
    first: date,
    last: date,
    include_unknown: bool,
    now: datetime | None = None,
    by_day: bool = True,
) -> list[SiteRow]:
    """Rows of these devices (plus unknown sources when include_unknown) between two IST days (inclusive). by_day
    False: stored rows come added up per source and site (see db_site_rows); demo rows stay per day."""
    now = now or utcnow()
    if demo:
        return demo_site_rows(db, devices, first, last, include_unknown, now)
    ids = [d.id for d in devices]
    if include_unknown:
        wanted = set(ids) | {0}
        return [r for r in db_site_rows(db, None, first, last, by_day) if r.device_id in wanted]
    return db_site_rows(db, ids, first, last, by_day) if ids else []


def top_sites(rows: Iterable[SiteRow], limit: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Sites by total bytes: [{site, app, category, rx, tx, sessions, sources: {(device_id, ip): [rx, tx]}}] and
    the grand total {rx, tx, sessions}."""
    by_site: dict[str, dict[str, Any]] = {}
    total = {"rx": 0, "tx": 0, "sessions": 0}
    for r in rows:
        s = by_site.setdefault(
            r.site, {"site": r.site, "app": None, "category": None, "rx": 0, "tx": 0, "sessions": 0, "sources": {}}
        )
        s["rx"] += r.rx
        s["tx"] += r.tx
        s["sessions"] += r.sessions
        s["app"] = s["app"] or r.app
        s["category"] = s["category"] or r.category
        src = s["sources"].setdefault((r.device_id, r.src_ip if r.device_id == 0 else ""), [0, 0])
        src[0] += r.rx
        src[1] += r.tx
        total["rx"] += r.rx
        total["tx"] += r.tx
        total["sessions"] += r.sessions
    ranked = sorted(by_site.values(), key=lambda s: (s["site"] == OTHER, -(s["rx"] + s["tx"]), s["site"]))
    return ranked[:limit], total


def iter_days(first: date, last: date) -> Iterable[date]:
    for i in range((last - first).days + 1):
        yield first + timedelta(days=i)
