"""Data used per device and network card, per IST calendar day (req 4: "which PC uses how much internet").

Source: the agent's per-card counters in Zabbix, `net.if.in["{GUID}"]` / `net.if.out["{GUID}"]` (template "Orbit
Windows", LLD, 1-minute values in bits per second, hourly trends; the card name is in the item tag `interface`).
Every 15 minutes (zabbix mode) `run_zabbix_usage` works out, per device, card and IST day, the bytes received and
sent and stores them in `device_data_usage` (one row per device + day + card, overwritten on every run, so a run
never counts twice):

- full hours: the hourly trend average x the seconds the hour really has values for (`num` x the item interval,
  at most 3600 s) / 8. An hour that crosses the IST midnight (UTC 18:00-19:00) is split by time.
- the current hour (and any hour whose trend is not written yet): the 1-minute history, each value x the time
  since the previous one (at most 3 intervals, so a PC that was off is not filled in) / 8.

Today and yesterday are recomputed on every run; a device seen for the first time is back-filled for 30 days
(as far as Zabbix still has trends). Rows are kept 400 days.

What the number is: ALL traffic of the PC's network cards, not only internet. It includes office traffic
(file shares, Remote Desktop to the RDP servers) and, on the trading LAN, the exchange market data. The split per
card and network purpose (office / trading / ...) shows where it went. Exact internet use per site comes from the
firewall's traffic logs (app/site_usage.py).

Demo mode stores nothing: `demo_rows` makes deterministic, realistic numbers on the fly from the host name, the
device type and the purpose of each card's network, so the dashboard shows the feature without Zabbix.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import re
import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from itertools import pairwise
from typing import Any, Literal, get_args

from sqlalchemy import case, delete, func, select
from sqlalchemy.orm import Session

from .market_hours import IST
from .models import Device, DeviceDataUsage, Network
from .timeutil import utcnow

log = logging.getLogger("orbit.data_usage")

AGENT_USAGE_TYPES = ("pc", "shared_pc", "server", "rdp_server", "rdp_client")
KEEP_DAYS = 400
BACKFILL_DAYS = 30
DEFAULT_DELAY = 60  # seconds, the template's net.if.* interval
MAX_GAP_INTERVALS = 3  # a history gap longer than this many intervals counts as "no data" (PC off)
ITEM_CHUNK = 100
BACKFILL_CHUNK = 20
# Orbit's own entries in Device.ips that are not network cards.
NOT_A_CARD = frozenset({"rdp client", "scan", "manual"})

IF_KEY_RE = re.compile(r"^net\.if\.(in|out)\[(.+)\]$")
# SNMP interface items (switches, firewalls) look like net.if.in[ifHCInOctets.3]: not agent cards.
SNMP_PARAM_RE = re.compile(r"^\"?if(hc)?(in|out)", re.IGNORECASE)
ITEM_NAME_RE = re.compile(r"^Interface (.+): bits (received|sent)$")


# ---- Days (IST) ---------------------------------------------------------------------------------------------


def ist_day(ts: datetime) -> date:
    return ts.astimezone(IST).date()


def ist_today(now: datetime | None = None) -> date:
    return ist_day(now or utcnow())


def day_window(day: date) -> tuple[datetime, datetime]:
    """The IST calendar day as a UTC interval [start, end)."""
    start = datetime(day.year, day.month, day.day, tzinfo=IST).astimezone(UTC)
    return start, start + timedelta(days=1)


def day_range(first: date, last: date) -> list[date]:
    n = (last - first).days
    return [first + timedelta(days=i) for i in range(n + 1)] if n >= 0 else []


# ---- Networks: which Orbit network (and purpose) a card's IP is in --------------------------------------------


@dataclass(frozen=True)
class NetInfo:
    cidr: str
    purpose: str
    name: str | None


class NetLookup:
    """Known networks, most specific first."""

    def __init__(self, networks: Iterable[Network]) -> None:
        nets: list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, NetInfo]] = []
        for n in networks:
            try:
                net = ipaddress.ip_network(n.cidr, strict=False)
            except ValueError:
                continue
            nets.append((net, NetInfo(n.cidr, n.purpose or "office", n.name)))
        nets.sort(key=lambda x: -x[0].prefixlen)
        self.nets = nets

    @classmethod
    def load(cls, db: Session) -> NetLookup:
        return cls(db.scalars(select(Network)).all())

    def find(self, ip: str | None) -> NetInfo | None:
        if not ip:
            return None
        try:
            addr = ipaddress.ip_address(ip.split("%", 1)[0])
        except ValueError:
            return None
        for net, info in self.nets:
            if addr.version == net.version and addr in net:
                return info
        return None

    def by_cidr(self, cidr: str | None) -> NetInfo | None:
        return next((info for _, info in self.nets if info.cidr == cidr), None) if cidr else None


def _is_v4(ip: Any) -> bool:
    try:
        return ipaddress.ip_address(str(ip)).version == 4
    except ValueError:
        return False


def device_cards(d: Device) -> list[dict[str, Any]]:
    """The device's network cards from orbit.ips: one entry per card name, its first IPv4 preferred."""
    out: dict[str, dict[str, Any]] = {}
    for e in d.ips or []:
        if not isinstance(e, dict):
            continue
        name = str(e.get("interface") or "").strip()
        if not name or name.lower() in NOT_A_CARD or (name.lower() == "mgmt" and d.discovered_by != "agent"):
            continue
        cur = out.get(name.lower())
        if cur is None or (not _is_v4(cur.get("ip")) and _is_v4(e.get("ip"))):
            out[name.lower()] = e
    return list(out.values())


def match_card(label: str, cards: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The orbit.ips card a Zabbix interface name belongs to (the connection name "Ethernet 2" or the adapter
    description "Realtek PCIe GbE Family Controller #2"; Zabbix reports one or the other depending on version)."""
    want = label.strip().lower()
    if not want:
        return None
    for c in cards:
        if str(c.get("interface") or "").strip().lower() == want:
            return c
    for c in cards:
        if str(c.get("description") or "").strip().lower() == want:
            return c
    return None


# ---- Rows (both sources) --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DailyRow:
    device_id: int
    day: date
    interface: str
    ip: str | None
    cidr: str | None
    purpose: str | None
    rx: int
    tx: int


def db_rows(db: Session, device_ids: list[int], first: date, last: date) -> list[DailyRow]:
    # Plain columns, not ORM objects: a month of every device is thousands of rows, read on each device list.
    u = DeviceDataUsage
    cols = (u.device_id, u.day, u.interface, u.ip, u.cidr, u.purpose, u.rx_bytes, u.tx_bytes)
    out: list[DailyRow] = []
    for i in range(0, len(device_ids), 500):
        chunk = device_ids[i : i + 500]
        q = select(*cols).where(u.device_id.in_(chunk), u.day >= first, u.day <= last)
        out.extend(
            DailyRow(dev, day, iface, ip, cidr, purpose, int(rx), int(tx))
            for dev, day, iface, ip, cidr, purpose, rx, tx in db.execute(q).tuples()
        )
    return out


def db_period_totals(db: Session, device_ids: list[int], today: date) -> dict[int, dict[str, Totals]]:
    """totals_by_device for the stored rows, added up in the database: one row per device instead of one per device,
    card and day (the device list asks for it on every refresh)."""
    u = DeviceDataUsage
    week = today - timedelta(days=6)

    def period(cond: Any) -> tuple[Any, ...]:
        return (
            func.sum(case((cond, u.rx_bytes), else_=0)),
            func.sum(case((cond, u.tx_bytes), else_=0)),
            func.count(case((cond, 1))),
            func.min(case((cond, u.day))),
        )

    out: dict[int, dict[str, Totals]] = {}
    for i in range(0, len(device_ids), 500):
        q = (
            select(u.device_id, *period(u.day == today), *period(u.day >= week), *period(u.day <= today))
            .where(u.device_id.in_(device_ids[i : i + 500]), u.day >= today - timedelta(days=29), u.day <= today)
            .group_by(u.device_id)
        )
        for dev, *values in db.execute(q).tuples():
            out[dev] = {
                name: Totals(int(rx or 0), int(tx or 0), first)
                for name, (rx, tx, n, first) in zip(
                    ("today", "7d", "30d"), (values[0:4], values[4:8], values[8:12]), strict=True
                )
                if n
            }
    return out


def usage_rows(
    db: Session, demo: bool, devices: list[Device], first: date, last: date, now: datetime | None = None
) -> list[DailyRow]:
    """Daily rows of these devices between two IST days (inclusive): stored rows, or demo numbers."""
    if not devices or last < first:
        return []
    if demo:
        return demo_rows(devices, NetLookup.load(db), first, last, now or utcnow())
    return db_rows(db, [d.id for d in devices], first, last)


def last_update(db: Session, device_id: int | None = None) -> datetime | None:
    q = select(func.max(DeviceDataUsage.updated_at))
    if device_id is not None:
        q = q.where(DeviceDataUsage.device_id == device_id)
    return db.scalar(q)


# ---- Totals for the device list (DeviceSummary.data_today / data_7d / data_30d) ---------------------------------


@dataclass
class Totals:
    rx: int = 0
    tx: int = 0
    first_day: date | None = None  # the earliest day with a row in the period

    def add(self, rx: int, tx: int, day: date | None = None) -> None:
        self.rx += rx
        self.tx += tx
        if day is not None and (self.first_day is None or day < self.first_day):
            self.first_day = day

    @property
    def total(self) -> int:
        return self.rx + self.tx


def totals_by_device(rows: Iterable[DailyRow], today: date) -> dict[int, dict[str, Totals]]:
    """device id -> {"today", "7d", "30d"} (7d / 30d end today). A period with no row at all is missing."""
    out: dict[int, dict[str, Totals]] = defaultdict(dict)
    for r in rows:
        age = (today - r.day).days
        if age < 0 or age >= 30:
            continue
        periods = ["30d"] + (["7d"] if age < 7 else []) + (["today"] if age == 0 else [])
        for p in periods:
            out[r.device_id].setdefault(p, Totals()).add(r.rx, r.tx, r.day)
    return out


def first_day(db: Session, demo: bool, device: Device, rows: list[DailyRow]) -> date | None:
    """The first IST day with data for one device: the oldest stored row (also before the range asked for); demo
    numbers exist only for the days they are made for. None without data."""
    if not rows:
        return None
    if demo:
        return min(r.day for r in rows)
    return db.scalar(select(func.min(DeviceDataUsage.day)).where(DeviceDataUsage.device_id == device.id))


def device_totals(
    db: Session, demo: bool, devices: list[Device], now: datetime | None = None
) -> dict[int, dict[str, Totals]]:
    now = now or utcnow()
    today = ist_today(now)
    first = today - timedelta(days=29)
    wanted = [d for d in devices if _collects(d)]
    if demo:
        return totals_by_device(usage_rows(db, demo, wanted, first, today, now), today)
    return db_period_totals(db, [d.id for d in wanted], today) if wanted else {}


def _collects(d: Device) -> bool:
    return d.discovered_by == "agent" and d.type in AGENT_USAGE_TYPES and d.state != "retired"


def attach_totals(db: Session, provider: Any, rows: list[tuple[Device, Any, Any]]) -> None:
    """Fill data_today / data_7d / data_30d / data_first_day of DeviceSummary rows (views.summaries). One query, no
    Zabbix call."""
    from .schemas import DataTotalsOut

    if not rows:
        return
    totals = device_totals(db, getattr(provider, "name", "") == "demo", [r[0] for r in rows])
    for d, _lv, s in rows:
        t = totals.get(d.id)
        if not t:
            continue
        for period, attr in (("today", "data_today"), ("7d", "data_7d"), ("30d", "data_30d")):
            if period in t:
                setattr(s, attr, DataTotalsOut(rx_bytes=t[period].rx, tx_bytes=t[period].tx))
        if "30d" in t:
            s.data_first_day = t["30d"].first_day


DeviceSort = Literal["data_today", "data_7d", "data_30d"]
DATA_SORTS: tuple[str, ...] = get_args(DeviceSort)


def sort_value(summary: Any, key: str | None) -> int:
    """Total bytes of a DeviceSummary for /devices?sort=data_today|data_7d|data_30d (no data sorts last)."""
    t = getattr(summary, key, None) if key in DATA_SORTS else None
    return -1 if t is None else int(t.rx_bytes) + int(t.tx_bytes)


# ---- Zabbix: bytes from trends + history ---------------------------------------------------------------------


def parse_delay(value: Any) -> int:
    """Zabbix item interval: "1m", "60s", "60", "1h" (flexible intervals and macros → the default)."""
    s = str(value or "").strip().split(";", 1)[0]
    m = re.fullmatch(r"(\d+)([smhd]?)", s)
    if not m:
        return DEFAULT_DELAY
    n = int(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
    return n if n > 0 else DEFAULT_DELAY


@dataclass(frozen=True)
class IfItem:
    itemid: str
    hostid: str
    direction: str  # "in" (received) | "out" (sent)
    param: str  # the key parameter (the card GUID)
    label: str  # the card name from the item tag "interface" (or the item name)
    delay: int
    value_type: int


def index_if_items(items: Iterable[dict[str, Any]]) -> list[IfItem]:
    out: list[IfItem] = []
    for it in items:
        m = IF_KEY_RE.match(str(it.get("key_") or ""))
        if not m:
            continue
        direction, param = m.group(1), m.group(2).strip()
        if SNMP_PARAM_RE.match(param):
            continue
        label = ""
        for tag in it.get("tags") or []:
            if isinstance(tag, dict) and tag.get("tag") == "interface" and tag.get("value"):
                label = str(tag["value"])
                break
        if not label:
            nm = ITEM_NAME_RE.match(str(it.get("name") or ""))
            label = nm.group(1) if nm else param.strip('"')
        out.append(
            IfItem(
                itemid=str(it.get("itemid")),
                hostid=str(it.get("hostid")),
                direction=direction,
                param=param,
                label=label[:128],
                delay=parse_delay(it.get("delay")),
                value_type=int(it.get("value_type") or 0),
            )
        )
    return out


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def trend_bytes(rows: list[dict[str, Any]], start: float, end: float, delay: int) -> tuple[float, bool, float | None]:
    """Bytes in [start, end) from hourly trend rows of ONE item (values in bits per second).
    Returns (bytes, had_data, end of the last trend hour seen or None)."""
    total = 0.0
    had = False
    last_end: float | None = None
    for r in rows:
        try:
            h = float(r["clock"])
            avg = float(r.get("value_avg") or 0.0)
            num = int(r.get("num") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        ov = _overlap(h, h + 3600, start, end)
        if ov <= 0 or num <= 0:
            continue
        covered = min(num * delay, 3600)
        total += max(0.0, avg) * covered * (ov / 3600.0) / 8.0
        had = True
        last_end = max(last_end or 0.0, h + 3600)
    return total, had, last_end


def history_bytes(rows: list[dict[str, Any]], start: float, end: float, delay: int) -> tuple[float, bool]:
    """Bytes in [start, end) from 1-minute history values of ONE item: each value is the average rate since the
    previous value; the gap is capped at MAX_GAP_INTERVALS intervals."""
    total = 0.0
    had = False
    prev: float | None = None
    cap = delay * MAX_GAP_INTERVALS
    for r in sorted(rows, key=lambda x: float(x.get("clock") or 0)):
        try:
            t = float(r["clock"]) + float(r.get("ns") or 0) / 1e9
            v = float(r["value"])
        except (KeyError, TypeError, ValueError):
            continue
        dt = min(t - prev, cap) if prev is not None else float(delay)
        prev = t
        if dt <= 0:
            continue
        ov = _overlap(t - dt, t, start, end)
        if ov <= 0:
            continue
        total += max(0.0, v) * ov / 8.0
        had = True
    return total, had


def _chunks(seq: list[Any], n: int) -> Iterable[list[Any]]:
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


def compute_item_days(
    client: Any, items: list[IfItem], days: list[date], now: datetime, chunk: int = ITEM_CHUNK
) -> dict[tuple[str, date], tuple[float, bool]]:
    """(itemid, day) -> (bytes, had_data) for every item and IST day."""
    if not items or not days:
        return {}
    now_ts = now.timestamp()
    windows = {d: tuple(x.timestamp() for x in day_window(d)) for d in days}
    first = min(w[0] for w in windows.values())
    first = first - first % 3600  # the UTC hour that starts before the first IST midnight
    by_id = {it.itemid: it for it in items}
    trends: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ids in _chunks(list(by_id), chunk):
        for r in client.trend_get(ids, int(first), int(now_ts)):
            trends[str(r.get("itemid"))].append(r)

    out: dict[tuple[str, date], tuple[float, bool]] = {}
    need_hist: dict[str, float] = {}  # itemid -> history needed from this time on
    for it in items:
        for d, (ws, we) in windows.items():
            if ws >= now_ts:
                continue
            b, had, last_end = trend_bytes(trends.get(it.itemid, []), ws, we, it.delay)
            out[(it.itemid, d)] = (b, had)
            hist_from = max(ws, last_end) if last_end is not None else ws
            if hist_from < min(we, now_ts) and now_ts - hist_from < 7 * 86400:
                need_hist[it.itemid] = min(need_hist.get(it.itemid, hist_from), hist_from)

    # History for the hours without a trend yet (normally only the current hour).
    for vt in {by_id[i].value_type for i in need_hist}:
        ids = [i for i in need_hist if by_id[i].value_type == vt]
        for part in _chunks(ids, chunk):
            since = min(need_hist[i] for i in part)
            rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for r in client.history_get(part, vt, int(since) - by_id[part[0]].delay, int(now_ts)):
                rows[str(r.get("itemid"))].append(r)
            for i in part:
                it = by_id[i]
                for d, (ws, we) in windows.items():
                    if ws >= now_ts:
                        continue
                    _b, _had, last_end = trend_bytes(trends.get(i, []), ws, we, it.delay)
                    hf = max(ws, last_end) if last_end is not None else ws
                    if hf >= min(we, now_ts):
                        continue
                    hb, hhad = history_bytes(rows.get(i, []), hf, min(we, now_ts), it.delay)
                    b, had = out.get((i, d), (0.0, False))
                    out[(i, d)] = (b + hb, had or hhad)
    return out


@dataclass
class UsageRunResult:
    devices: int = 0
    items: int = 0
    rows_written: int = 0
    backfilled: int = 0


def run_zabbix_usage(db: Session, client: Any, now: datetime | None = None) -> UsageRunResult:
    """Recompute today + yesterday for every agent device in Zabbix (30 days for devices without rows yet)."""
    now = now or utcnow()
    today = ist_today(now)
    res = UsageRunResult()
    devices = [
        d
        for d in db.scalars(
            select(Device).where(
                Device.zabbix_host_id.is_not(None),
                Device.state != "retired",
                Device.discovered_by == "agent",
                Device.type.in_(AGENT_USAGE_TYPES),
            )
        ).all()
    ]
    if not devices:
        return res
    by_host = {str(d.zabbix_host_id): d for d in devices}
    raw = client.call(
        "item.get",
        {
            "output": ["itemid", "hostid", "key_", "name", "value_type", "delay"],
            "hostids": list(by_host),
            "search": {"key_": ["net.if.in[", "net.if.out["]},
            "searchByAny": True,
            "startSearch": True,
            "monitored": True,
            "selectTags": ["tag", "value"],
        },
    )
    items = [it for it in index_if_items(raw or []) if it.hostid in by_host]
    res.devices, res.items = len(devices), len(items)
    if not items:
        return res
    have_rows = set(
        db.scalars(
            select(DeviceDataUsage.device_id).where(DeviceDataUsage.device_id.in_([d.id for d in devices])).distinct()
        ).all()
    )
    recent = [today - timedelta(days=1), today]
    backfill = day_range(today - timedelta(days=BACKFILL_DAYS), today)
    new_items = [it for it in items if by_host[it.hostid].id not in have_rows]
    old_items = [it for it in items if by_host[it.hostid].id in have_rows]
    values = compute_item_days(client, old_items, recent, now)
    if new_items:
        values.update(compute_item_days(client, new_items, backfill, now, chunk=BACKFILL_CHUNK))
        res.backfilled = len({it.hostid for it in new_items})
    res.rows_written = store_item_days(db, items, by_host, values, now)
    db.commit()
    return res


def store_item_days(
    db: Session,
    items: list[IfItem],
    by_host: dict[str, Device],
    values: dict[tuple[str, date], tuple[float, bool]],
    now: datetime,
) -> int:
    """Sum in/out items per device + card + day and upsert device_data_usage (the new value replaces the old)."""
    nets = NetLookup.load(db)
    acc: dict[tuple[int, date, str], dict[str, Any]] = {}
    item_by_id = {it.itemid: it for it in items}
    for (itemid, day), (b, had) in values.items():
        if not had:
            continue
        it = item_by_id[itemid]
        d = by_host[it.hostid]
        card = match_card(it.label, device_cards(d))
        label = str(card.get("interface")) if card else it.label
        ip = str(card.get("ip")) if card and card.get("ip") else None
        info = nets.find(ip)
        key = (d.id, day, label[:128])
        a = acc.setdefault(key, {"rx": 0.0, "tx": 0.0, "ip": ip, "cidr": info.cidr if info else None})
        a["purpose"] = info.purpose if info else None
        a["rx" if it.direction == "in" else "tx"] += b
    if not acc:
        return 0
    existing = {
        (r.device_id, r.day, r.interface): r
        for r in db.scalars(
            select(DeviceDataUsage).where(
                DeviceDataUsage.device_id.in_({k[0] for k in acc}), DeviceDataUsage.day.in_({k[1] for k in acc})
            )
        ).all()
    }
    for key, a in acc.items():
        row = existing.get(key)
        if row is None:
            row = DeviceDataUsage(device_id=key[0], day=key[1], interface=key[2])
            db.add(row)
        row.ip, row.cidr, row.purpose = a["ip"], a["cidr"], a.get("purpose")
        row.rx_bytes, row.tx_bytes = round(a["rx"]), round(a["tx"])
        row.updated_at = now
    return len(acc)


def prune(db: Session, now: datetime | None = None) -> int:
    cutoff = ist_today(now) - timedelta(days=KEEP_DAYS)
    n = db.execute(delete(DeviceDataUsage).where(DeviceDataUsage.day < cutoff)).rowcount or 0
    db.commit()
    return int(n)


# ---- Demo numbers -----------------------------------------------------------------------------------------------


def _hf(*parts: object) -> float:
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(h[:6], "big") / float(1 << 48)


@lru_cache(maxsize=65536)
def _demo_full_day(hostname: str, dtype: str, card: str, purpose: str, day: date) -> tuple[int, int]:
    """A whole day's (rx, tx) bytes for one card: stable for the same inputs."""
    weekend = day.weekday() >= 5
    size = _hf(hostname, card, "size")
    r, t = _hf(hostname, card, day, "r"), _hf(hostname, card, day, "t")
    if purpose == "management":
        rx = 5e6 + r * 45e6
        tx = rx * (0.5 + t)
    elif dtype == "rdp_server":
        # Remote Desktop: the screen goes out, keyboard/mouse and files come in.
        rx = (6e9 + size * 18e9) * (0.7 + 0.6 * r) * (0.15 if weekend else 1.0)
        tx = rx * (1.2 + 0.8 * t)
    elif dtype == "server":
        rx = (3e9 + size * 12e9) * (0.7 + 0.6 * r) * (0.4 if weekend else 1.0)
        tx = rx * (0.5 + t)
    elif purpose == "trading":
        # Market data feeds: big downloads on trading days, almost nothing at the weekend.
        rx = (30e6 + r * 120e6) if weekend else (4e9 + size * 14e9) * (0.8 + 0.4 * r)
        tx = rx * (0.03 + 0.04 * t)
    else:
        heavy = _hf(hostname, "heavy") < 0.12  # a few PCs stream video all day
        base = (0.3e9 + size * 2.2e9) * (2.5 if heavy else 1.0) * (1.8 if dtype == "shared_pc" else 1.0)
        rx = base * (0.6 + 0.8 * r) * (0.05 if weekend else 1.0)
        tx = rx * (0.06 + 0.14 * t)
    return int(rx), int(tx)


# Cumulative share of a day's traffic by IST hour (office hours / market hours carry most of it).
_OFFICE_CURVE = [(0.0, 0.0), (9.0, 0.05), (19.0, 0.93), (24.0, 1.0)]
_TRADING_CURVE = [(0.0, 0.0), (9.0, 0.03), (15.5, 0.85), (23.5, 0.99), (24.0, 1.0)]


def _day_fraction(hour: float, purpose: str) -> float:
    curve = _TRADING_CURVE if purpose == "trading" else _OFFICE_CURVE
    for (h0, f0), (h1, f1) in pairwise(curve):
        if hour <= h1:
            return f0 + (f1 - f0) * (hour - h0) / (h1 - h0)
    return 1.0


def demo_rows(devices: list[Device], nets: NetLookup, first: date, last: date, now: datetime) -> list[DailyRow]:
    today = ist_today(now)
    local = now.astimezone(IST)
    hour = local.hour + local.minute / 60.0
    out: list[DailyRow] = []
    for d in devices:
        if not _collects(d):
            continue
        since = ist_day(d.created_at) if d.state == "pending" and d.created_at else first
        for card in device_cards(d):
            ip = str(card.get("ip") or "") or None
            if ip is None or not _is_v4(ip):
                continue
            info = nets.find(ip)
            purpose = info.purpose if info else "office"
            label = str(card.get("interface"))
            for day in day_range(max(first, since), min(last, today)):
                rx, tx = _demo_full_day(d.hostname, d.type, label, purpose, day)
                if day == today:
                    f = _day_fraction(hour, purpose)
                    rx, tx = int(rx * f), int(tx * f)
                out.append(
                    DailyRow(d.id, day, label, ip, info.cidr if info else None, info.purpose if info else None, rx, tx)
                )
    return out


# ---- Background loop (zabbix mode) -----------------------------------------------------------------------------


async def usage_loop(app: Any) -> None:
    """Every 15 min: bytes per card and day from Zabbix. Every 5 min: bytes per site from the firewall syslog
    files. Once a day: drop old rows. Never raises (a failed run is logged and retried on the next tick)."""
    from .providers.zabbix import ZabbixError, ZabbixProvider
    from .site_usage import SiteUsageReader, maintain

    provider = app.state.provider
    settings = app.state.settings
    factory = app.state.sessionmaker
    zbx = provider if isinstance(provider, ZabbixProvider) else None
    reader = SiteUsageReader(settings.syslog_dir) if settings.syslog_dir else None
    next_nic = next_sites = next_prune = 0.0

    def nic_once() -> None:
        with factory() as db:
            r = run_zabbix_usage(db, zbx.client)  # type: ignore[union-attr]
            log.info("data usage: %s devices, %s items, %s rows", r.devices, r.items, r.rows_written)

    def sites_once() -> None:
        with factory() as db:
            r = reader.run(db)  # type: ignore[union-attr]
            if r.lines:
                log.info("site usage: %s lines, %s events, %s rows, %s errors", r.lines, r.events, r.rows, r.errors)

    def prune_once() -> None:
        with factory() as db:
            prune(db)
            maintain(db)

    while True:
        mono = time.monotonic()
        jobs: list[tuple[str, Any]] = []
        if zbx is not None and mono >= next_nic:
            next_nic = mono + 15 * 60
            jobs.append(("data usage", nic_once))
        if reader is not None and reader.available() and mono >= next_sites:
            next_sites = mono + 5 * 60
            jobs.append(("site usage", sites_once))
        if mono >= next_prune:
            next_prune = mono + 24 * 3600
            jobs.append(("usage clean-up", prune_once))
        for name, fn in jobs:
            try:
                await asyncio.to_thread(fn)
            except ZabbixError as exc:
                log.warning("%s failed: %s", name, exc)
            except Exception:
                log.exception("%s crashed", name)
        await asyncio.sleep(30)
