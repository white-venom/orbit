"""Deterministic demo data. Values change slowly with time buckets so the UI looks alive but stable."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .. import exchange_lines as exl
from .. import market_hours as mhours
from ..models import Device, Firewall, Line
from ..timeutil import utcnow
from .base import (
    RANGE_SECONDS,
    RANGE_STEP,
    DeviceLive,
    FirewallLive,
    FirewallTest,
    LineLive,
    LiveApp,
    LiveProcess,
    LiveScreen,
    LiveSession,
    LiveUser,
    LiveUsers,
    Points,
    Provider,
    StaticIpCheck,
    SwitchLive,
    SwitchPortLive,
    WanLive,
    users_to_sessions,
)

# ---- Shared demo layout (also used by app.seed) ---------------------------------

# (branch code, branch name, is_head_office, [(room code, room name, pc count)])
LAYOUT: list[tuple[str, str, bool, list[tuple[str, str, int]]]] = [
    (
        "HO",
        "Head Office",
        True,
        [("R1", "Accounts", 25), ("R2", "Sales", 25), ("R3", "IT", 15), ("SR", "Server Room", 0)],
    ),
    ("BR1", "Branch 1", False, [("R1", "Billing", 18), ("R2", "Stores", 18)]),
    ("BR2", "Branch 2", False, [("R1", "Billing", 17), ("R2", "Dispatch", 17)]),
    ("BR3", "Branch 3", False, [("R1", "Office", 15)]),
]
RDP_SERVER_COUNT = 20
DEGRADED_LINE_NAME = "Jio Leased Line"
# Trading lines: (member, segments, provider, pair role, probe IPs). Generic names and made-up private
# IPs; the real members and gateway IPs are entered by the admin. NSE/BSE answer in 2-8 ms, MCX in 3-10 ms.
EXCHANGE_LINES: list[tuple[str, list[str], str, str | None, list[str]]] = [
    ("Member A", ["NSE", "BSE", "MCX"], "Tata", "primary", ["172.19.10.1", "172.19.10.2"]),
    ("Member A", ["NSE", "BSE", "MCX"], "Airtel", "backup", ["172.19.20.1"]),
    ("Member B", ["NSE"], "Tata", "primary", ["172.20.10.1"]),
    ("Member B", ["NSE"], "Airtel", "backup", ["172.20.20.1"]),
    ("BSE colo", ["BSE"], "Tata", None, ["172.21.10.1"]),  # a single line, no backup
]
DEGRADED_EXCHANGE_LINE = "Member A Airtel"
DEMO_LINE_CHECKER = "HO-SR-APP01"  # the server that pings the exchange IPs in the demo
EXCHANGE_LATENCY = {"NSE": (4.5, 1.5), "BSE": (4.8, 1.6), "MCX": (6.3, 2.0)}  # (base ms, swing ms)
WARNING_FIREWALL_NAME = "HO-SOPHOS-01"
BRANCH_SUBNET = {"BR1": "10.10.1", "BR2": "10.10.2", "BR3": "10.10.3"}
# Shared PC / trading LAN demo (seed._add_trading_examples): a Windows Server desktop used by 3 people, a
# dealer PC on the trading LAN only (always "LAN only", which is normal there), and a pending shared PC.
DEMO_SHARED_PC = "HO-R1-SPC01"
DEMO_TRADING_PC = "HO-R1-TRD01"
DEMO_PENDING_SHARED = "WIN-7Q2HD5L8KMN"
DEMO_TRADING_ONLY = frozenset({DEMO_TRADING_PC})
FIRST_NAMES = [
    "pankaj",
    "sujeet",
    "ramesh",
    "neha",
    "amit",
    "pooja",
    "vikas",
    "sunita",
    "rahul",
    "anjali",
    "deepak",
    "kavita",
    "manoj",
    "priya",
    "sanjay",
    "ritu",
    "ajay",
    "meena",
    "rohit",
    "seema",
    "arun",
    "nisha",
    "vivek",
    "geeta",
    "sachin",
    "komal",
    "naveen",
    "rekha",
    "ashok",
    "divya",
]


def rdp_server_name(n: int) -> str:
    return f"HO-SR-RDP{n:02d}"


def branch_clients() -> list[tuple[str, str]]:
    """(hostname, ip) for every branch PC in the layout. These PCs use the head office RDP servers."""
    out: list[tuple[str, str]] = []
    for code, _name, is_ho, rooms in LAYOUT:
        if is_ho:
            continue
        host_n = 100
        for room_code, _room_name, count in rooms:
            for i in range(1, count + 1):
                out.append((f"{code}-{room_code}-PC{i:02d}", f"{BRANCH_SUBNET[code]}.{host_n}"))
                host_n += 1
    return out


def user_for(hostname: str) -> str:
    m = re.match(r"^([A-Z0-9]+)-", hostname)
    prefix = m.group(1).lower() if m else "user"
    return f"{FIRST_NAMES[int(_h(hostname, 'user') * len(FIRST_NAMES))]}.{prefix}"


# ---- Deterministic helpers --------------------------------------------------------


def _h(*parts: object) -> float:
    digest = hashlib.blake2b("|".join(str(p) for p in parts).encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2**64


def _bucket(ts: float, seconds: int) -> int:
    return int(ts // seconds)


def _wave(key: str, ts: float, base: float, amp: float, period: float = 5400.0) -> float:
    phase = _h(key, "phase") * 2 * math.pi
    slow = math.sin(2 * math.pi * ts / period + phase)
    b = _bucket(ts, 300)
    # Interpolate noise between 5-minute buckets so series stay smooth.
    frac = (ts % 300) / 300
    noise = (_h(key, b) * (1 - frac) + _h(key, b + 1) * frac) - 0.5
    return base + amp * slow + amp * 0.6 * noise


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _is_online(hostname: str, dtype: str, ts: float) -> bool:
    if dtype in ("server", "shared_pc") or hostname in DEMO_TRADING_ONLY:
        return True  # the trading-LAN example must always show its "LAN only (expected)" state
    if dtype == "rdp_server":
        return _h(hostname, "off", _bucket(ts, 3600)) >= 0.03
    if dtype in ("switch", "printer", "firewall"):
        return _h(hostname, "off", _bucket(ts, 3600)) >= 0.02
    if dtype == "unknown":
        return _h(hostname, "off", _bucket(ts, 3600)) >= 0.3
    return _h(hostname, "off", _bucket(ts, 7200)) >= 0.08


def _cpu(hostname: str, dtype: str, ts: float) -> float:
    if dtype == "rdp_server":
        return round(_clamp(_wave(hostname + "cpu", ts, 38 + 20 * _h(hostname, "cb"), 14), 2, 99), 1)
    if dtype == "server":
        return round(_clamp(_wave(hostname + "cpu", ts, 18, 8), 1, 99), 1)
    return round(_clamp(_wave(hostname + "cpu", ts, 12 + 25 * _h(hostname, "cb"), 10), 1, 99), 1)


def _ram(hostname: str, dtype: str, ts: float) -> float:
    base = 68 if dtype == "rdp_server" else 52
    return round(_clamp(_wave(hostname + "ram", ts, base + 18 * _h(hostname, "rb"), 6, 14400), 10, 99), 1)


def _net(hostname: str, dtype: str, ts: float, direction: str) -> float:
    if dtype == "rdp_server":
        base, amp = 12e6, 6e6
    elif dtype == "server":
        base, amp = 25e6, 15e6
    elif dtype in ("switch", "printer"):
        base, amp = 40e3, 20e3
    else:
        base, amp = 600e3, 450e3
    scale = 0.25 if direction == "tx" else 1.0
    return round(max(0.0, _wave(hostname + direction, ts, base * scale, amp * scale, 1800)), 0)


class DemoProvider(Provider):
    name = "demo"

    def __init__(self, now_fn: Any = None) -> None:
        self._now = now_fn or utcnow

    # ---- devices ----------------------------------------------------------------
    def device_live(self, devices: list[Device]) -> dict[int, DeviceLive]:
        now = self._now()
        ts = now.timestamp()
        out: dict[int, DeviceLive] = {}
        rdp_counts: dict[str, int] | None = None
        for d in devices:
            if d.state == "retired":
                out[d.id] = DeviceLive()
                continue
            online = _is_online(d.hostname, d.type, ts)
            live = DeviceLive(online="online" if online else "offline")
            has_agent = d.discovered_by == "agent"
            if not online:
                live.internet = "offline" if has_agent else "unknown"
                live.health = "critical" if d.state == "approved" else "unknown"
                out[d.id] = live
                continue
            live.last_seen_at = now
            if not has_agent:
                live.health = "ok"
                live.rx_bps = _net(d.hostname, d.type, ts, "rx") if d.type == "switch" else None
                live.tx_bps = _net(d.hostname, d.type, ts, "tx") if d.type == "switch" else None
                out[d.id] = live
                continue
            live.internet = "lan_only" if _h(d.hostname, "lan", _bucket(ts, 6 * 3600)) < 0.04 else "internet_ok"
            if d.hostname in DEMO_TRADING_ONLY:
                live.internet = "lan_only"  # the trading LAN has no gateway
            live.cpu_pct = _cpu(d.hostname, d.type, ts)
            live.ram_pct = _ram(d.hostname, d.type, ts)
            live.rx_bps = _net(d.hostname, d.type, ts, "rx")
            live.tx_bps = _net(d.hostname, d.type, ts, "tx")
            day_start = datetime.fromtimestamp(_bucket(ts, 86400) * 86400, UTC) + timedelta(hours=2, minutes=30)
            if d.type in ("server", "rdp_server", "shared_pc"):
                boot = day_start - timedelta(
                    days=3 + int(_h(d.hostname, "boot") * 20), minutes=int(_h(d.hostname, "bm") * 300)
                )
            else:
                boot = day_start + timedelta(minutes=int(_h(d.hostname, "bm", day_start.date()) * 40))
                if boot > now:
                    boot -= timedelta(days=1)
            live.uptime_seconds = int((now - boot).total_seconds())
            if d.type in ("pc", "rdp_client", "shared_pc"):
                live.logged_in_user = user_for(d.hostname)
                live.last_input_at = now - timedelta(seconds=int(_h(d.hostname, "idle", _bucket(ts, 300)) ** 3 * 1800))
            if d.type == "rdp_server":
                if rdp_counts is None:
                    wanted = {x.hostname.upper() for x in devices if x.type == "rdp_server"}
                    rdp_counts = {name: len(v) for name, v in _rdp_plan(ts, wanted).items()}
                live.users_count = rdp_counts.get(d.hostname.upper(), 0)
            elif d.type in USER_TYPES:
                plan = _pc_user_plan(d.hostname, d.type, ts)
                live.users_count = len(plan)
                if not plan:
                    live.logged_in_user = None  # no one logged in right now
            disk_low = False
            for disk in (d.hardware or {}).get("disks", []):
                size = disk.get("size_gb") or 0
                if size and (disk.get("free_gb") or 0) / size < 0.1:
                    disk_low = True
            live.health = "warning" if (live.cpu_pct > 90 or live.ram_pct > 92 or disk_low) else "ok"
            out[d.id] = live
        return out

    # ---- RDP ----------------------------------------------------------------------
    def sessions(self, servers: list[Device]) -> dict[int, list[LiveSession]]:
        # Same data as users(), like the real agent (orbit.users feeds the RDP session list): the RDP servers,
        # shared PCs, servers and PCs (live.session_hosts decides which sessions are RDP sessions).
        rdp = [s for s in servers if s.type == "rdp_server"]
        out = {sid: users_to_sessions(lu) for sid, lu in self._rdp_users(rdp, self._now()).items()}
        types = {s.id: s.type for s in servers}
        for sid, lu in self.users([s for s in servers if s.type in ("shared_pc", "server", "pc")]).items():
            sessions = users_to_sessions(lu)
            # Office PCs: only while someone works on them from another machine (the rest have their console user).
            if types.get(sid) != "pc" or any(s.client_name for s in sessions):
                out.setdefault(sid, sessions)
        return out

    # ---- logged-in users and their resources ----------------------------------------
    def users(self, devices: list[Device]) -> dict[int, LiveUsers]:
        now = self._now()
        ts = now.timestamp()
        out: dict[int, LiveUsers] = self._rdp_users([d for d in devices if d.type == "rdp_server"], now)
        for d in devices:
            if d.type not in USER_TYPES or d.discovered_by != "agent" or d.state == "retired":
                continue
            if not _is_online(d.hostname, d.type, ts):
                continue
            out[d.id] = _pc_users(d, now)
        return out

    def _rdp_users(self, servers: list[Device], now: datetime) -> dict[int, LiveUsers]:
        ts = now.timestamp()
        plan = _rdp_plan(ts, {s.hostname.upper() for s in servers if s.state != "retired"})
        out: dict[int, LiveUsers] = {}
        for s in servers:
            if s.state == "retired" or not _is_online(s.hostname, "rdp_server", ts):
                continue
            out[s.id] = _rdp_server_users(s, plan.get(s.hostname.upper(), []), now)
        return out

    # ---- lines ----------------------------------------------------------------------
    def line_live(self, lines: list[Line], at: datetime | None = None) -> dict[int, LineLive]:
        # `at`: evaluate the model at a past time (line_metrics). Never swap self._now for that: requests run in
        # threads, and another request would then see the past time (a stale session list, refused remote links).
        now = at or self._now()
        ts = now.timestamp()
        out: dict[int, LineLive] = {}
        for ln in lines:
            if exl.is_exchange(ln):
                out[ln.id] = _demo_exchange_line(ln, now)
                continue
            degraded = ln.name == DEGRADED_LINE_NAME
            key = f"line{ln.id}{ln.name}"
            base_lat = 22.0 if ln.kind == "broadband" else 9.0
            latency = _wave(key + "lat", ts, 120 if degraded else base_lat, 35 if degraded else 3)
            loss = _clamp(_wave(key + "loss", ts, 5.0, 2.0), 1.5, 15) if degraded else 0.0
            speed = (ln.speed_mbps or 50) * 1e6
            rx = max(0.0, _wave(key + "rx", ts, speed * 0.35, speed * 0.2, 2700))
            tx = max(0.0, _wave(key + "tx", ts, speed * 0.12, speed * 0.08, 2700))
            checks = []
            for i, ip in enumerate(ln.static_ips or []):
                ok = not (degraded and i == len(ln.static_ips) - 1)
                checks.append(StaticIpCheck(ip=ip, outside_ok=ok, latency_ms=round(latency + 4 + i, 1) if ok else None))
            out[ln.id] = LineLive(
                state="degraded" if degraded else "up",
                latency_ms=round(max(1.0, latency), 1),
                loss_pct=round(loss, 1),
                rx_bps=round(rx),
                tx_bps=round(tx),
                inside_ok=True,
                outside_ok=True if ln.static_ips else None,
                static_ip_checks=checks,
                uptime_pct_30d=97.84 if degraded else round(99.2 + _h(key, "up") * 0.79, 2),
            )
        return out

    # ---- firewalls --------------------------------------------------------------------
    def firewall_live(self, firewalls: list[Firewall], lines: list[Line]) -> dict[int, FirewallLive]:
        ts = self._now().timestamp()
        line_state = self.line_live(lines)
        out: dict[int, FirewallLive] = {}
        branch_codes = ["BR1", "BR2", "BR3"]
        for fw in firewalls:
            warn = fw.name == WARNING_FIREWALL_NAME
            cpu = _clamp(_wave(fw.name + "cpu", ts, 82 if warn else 22, 6), 1, 99)
            mem = _clamp(_wave(fw.name + "mem", ts, 71 if warn else 45, 4), 5, 99)
            wans: list[WanLive] = []
            for n, ln in enumerate(sorted((x for x in lines if x.firewall_id == fw.id), key=lambda x: x.id), start=1):
                lv = line_state.get(ln.id, LineLive())
                wans.append(WanLive(ln.firewall_port or f"wan{n}", ln.id, lv.state, lv.rx_bps, lv.tx_bps))
            is_ho = fw.name.startswith("HO-")
            tunnels: list[dict[str, Any]] = (
                [
                    {"name": f"HO-to-{c}", "up": not (c == "BR3" and _h(fw.name, "vpn", _bucket(ts, 3600)) < 0.2)}
                    for c in branch_codes
                ]
                if is_ho
                else [{"name": "to-HO", "up": True}]
            )
            default_fw = "v7.2.8 build1639 (GA)" if fw.brand == "fortigate" else "SFOS 20.0.1 MR-1"
            out[fw.id] = FirewallLive(
                health="warning" if warn else "ok",
                online="online",
                cpu_pct=round(cpu, 1),
                mem_pct=round(mem, 1),
                sessions=int(_wave(fw.name + "ses", ts, 2400 if is_ho else 600, 400 if is_ho else 120)),
                uptime_seconds=int(86400 * (12 + 40 * _h(fw.name, "up")) + ts % 86400),
                firmware=fw.firmware or default_fw,
                wan=wans,
                vpn_tunnels=tunnels,
                threats_24h=int(_h(fw.name, "thr", _bucket(ts, 3600)) * 40),
                api_connected=True,
                snmp_connected=True,
            )
        return out

    # ---- metrics ------------------------------------------------------------------------
    def device_metrics(self, device: Device, metric: str, range_: str) -> Points:
        def value(ts: float) -> float:
            if metric == "cpu":
                return _cpu(device.hostname, device.type, ts)
            if metric == "ram":
                return _ram(device.hostname, device.type, ts)
            if metric in ("rx", "tx"):
                return _net(device.hostname, device.type, ts, metric)
            return round(max(0.3, _wave(device.hostname + "lat", ts, 1.5, 0.8)), 2)

        return self._series(value, range_)

    def line_metrics(self, line: Line, metric: str, range_: str) -> Points:
        def value(ts: float) -> float:
            # Evaluate the same model as line_live at a past time.
            lv = self.line_live([line], at=datetime.fromtimestamp(ts, UTC))[line.id]
            if metric == "latency":
                return lv.latency_ms or 0.0
            if metric == "loss":
                return lv.loss_pct or 0.0
            if metric == "rx":
                return lv.rx_bps or 0.0
            return lv.tx_bps or 0.0

        return self._series(value, range_)

    def _series(self, fn: Any, range_: str) -> Points:
        span = RANGE_SECONDS[range_]
        step = RANGE_STEP[range_]
        end = int(self._now().timestamp()) // step * step
        return [(datetime.fromtimestamp(t, UTC), float(fn(float(t)))) for t in range(end - span + step, end + 1, step)]

    def test_firewall(self, firewall: Firewall, snmp: dict[str, Any] | None, api: Any) -> FirewallTest:
        return FirewallTest(snmp_ok=True, api_ok=True, message="Demo mode: no real connection was made.")

    def firewall_panel(self, firewall: Firewall, api: Any) -> dict[str, Any]:
        """Request 53, demo mode: a FortiGate-like sample through the real mapping (firewalls/fortigate.map_panel)."""
        from ..firewalls.fortigate import map_panel

        wan = "203.0.113.10"
        interfaces = [
            {
                "name": "wan1",
                "alias": "Airtel lease line",
                "role": "wan",
                "ip": f"{wan} 255.255.255.248",
                "allowaccess": "ping",
            },
            {
                "name": "wan2",
                "alias": "Tata lease line",
                "role": "wan",
                "ip": "198.51.100.20 255.255.255.248",
                "allowaccess": "ping https",
            },
            {
                "name": "lan",
                "alias": "Office LAN",
                "role": "lan",
                "ip": f"{firewall.mgmt_ip} 255.255.255.0",
                "allowaccess": "ping https ssh snmp",
            },
            {
                "name": "trading",
                "alias": "Trading LAN",
                "role": "lan",
                "ip": "192.168.72.1 255.255.255.0",
                "allowaccess": "ping",
            },
        ]
        vips = [
            {
                "name": "orbit-door",
                "extip": wan,
                "extintf": "wan1",
                "portforward": "enable",
                "extport": "8444",
                "mappedip": [{"range": "192.168.5.67"}],
                "mappedport": "8444",
                "protocol": "tcp",
            },
            {
                "name": "rdp-gateway",
                "extip": wan,
                "extintf": "wan1",
                "portforward": "enable",
                "extport": "443",
                "mappedip": [{"range": "192.168.5.20"}],
                "mappedport": "443",
                "protocol": "tcp",
            },
            {
                "name": "mail-relay",
                "extip": "198.51.100.21",
                "extintf": "wan2",
                "portforward": "disable",
                "mappedip": [{"range": "192.168.5.30"}],
            },
        ]
        policies = [
            {
                "policyid": 1,
                "name": "LAN to internet",
                "srcintf": [{"name": "lan"}],
                "dstintf": [{"name": "wan1"}],
                "srcaddr": [{"name": "all"}],
                "dstaddr": [{"name": "all"}],
                "service": [{"name": "ALL"}],
                "action": "accept",
                "status": "enable",
            },
            {
                "policyid": 2,
                "name": "Orbit door",
                "srcintf": [{"name": "wan1"}],
                "dstintf": [{"name": "lan"}],
                "srcaddr": [{"name": "all"}],
                "dstaddr": [{"name": "orbit-door"}],
                "service": [{"name": "Orbit-8444"}],
                "action": "accept",
                "status": "enable",
            },
            {
                "policyid": 3,
                "name": "RDP gateway",
                "srcintf": [{"name": "wan1"}],
                "dstintf": [{"name": "lan"}],
                "srcaddr": [{"name": "all"}],
                "dstaddr": [{"name": "rdp-gateway"}],
                "service": [{"name": "HTTPS"}],
                "action": "accept",
                "status": "enable",
            },
            {
                "policyid": 4,
                "name": "Old FTP",
                "srcintf": [{"name": "wan2"}],
                "dstintf": [{"name": "lan"}],
                "srcaddr": [{"name": "all"}],
                "dstaddr": [{"name": "mail-relay"}],
                "service": [{"name": "FTP"}],
                "action": "accept",
                "status": "disable",
            },
        ]
        services = [{"name": "Orbit-8444", "tcp-portrange": "8444"}]
        return map_panel(
            interfaces, vips, policies, services, ["Demo mode: sample data, no real firewall was contacted."]
        )

    # ---- managed switches -------------------------------------------------------------------
    def switch_live(self, switches: list[Device], known: list[Device]) -> dict[int, SwitchLive]:
        ts = self._now().timestamp()
        by_name = {d.hostname.upper(): d for d in known if d.state != "retired"}
        return {sw.id: _demo_switch(sw, by_name, ts) for sw in switches if sw.state != "retired"}


# ---- Demo exchange lines ------------------------------------------------------------------------


def _demo_exchange_line(ln: Line, now: datetime) -> LineLive:
    """Realistic exchange-line pings: a few ms, no loss; DEGRADED_EXCHANGE_LINE loses 3-5 % of pings."""
    ts = now.timestamp()
    degraded = ln.name == DEGRADED_EXCHANGE_LINE
    segs = exl.segments(ln)
    slowest = "MCX" if "MCX" in segs else "BSE" if segs == ["BSE"] else "NSE"
    base, swing = EXCHANGE_LATENCY[slowest]
    key = f"xline{ln.id}{ln.name}"
    probes: list[exl.ProbeResult] = []
    for i, ip in enumerate(ln.probe_ips or []):
        lat = _clamp(_wave(f"{key}{ip}lat", ts, base + 0.4 * i, swing, 1800), 1.5, 12.0)
        loss = _clamp(_wave(f"{key}{ip}loss", ts, 4.0, 1.0), 3.0, 5.0) if degraded else 0.0
        probes.append(
            exl.ProbeResult(
                ip=ip,
                ok=True,
                latency_ms=round(lat, 1),
                max_ms=round(lat * (1.6 if degraded else 1.3), 1),
                loss_pct=round(loss, 1),
                source="demo",
            )
        )
    state, latency, loss_pct = exl.line_state(probes, exl.threshold_ms(ln))
    mh = exl.market(ln)
    today = mhours.today_window(mh, now)
    speed = (ln.speed_mbps or 10) * 1e6
    return LineLive(
        state=state,
        latency_ms=latency,
        loss_pct=loss_pct,
        rx_bps=round(max(0.0, _wave(key + "rx", ts, speed * 0.25, speed * 0.15, 2700))),
        tx_bps=round(max(0.0, _wave(key + "tx", ts, speed * 0.1, speed * 0.05, 2700))),
        probe_checks=probes,
        market_uptime_today_pct=(98.9 if degraded else 100.0) if today else None,
        market_uptime_30d_pct=99.21 if degraded else round(99.9 + _h(key, "up") * 0.09, 2),
    )


# ---- Demo switch layouts ----------------------------------------------------------------------
# Which devices hang off which port. Rooms without a managed switch sit behind an unmanaged one,
# which shows up as one port with many MACs (an uplink).


@dataclass
class _SwitchPlan:
    model: str
    ports: int
    name_fmt: str
    access: list[str]  # hostnames on ports 1..n, in order
    extra: dict[int, tuple[str, str | None]]  # port -> (alias, attached hostname or None)
    behind: dict[int, list[str]]  # port -> hostnames behind an unmanaged switch
    neighbor: dict[int, str]  # port -> LLDP neighbour (a switch)
    wan: dict[int, str]  # port -> firewall name (uplink with the firewall's MAC table)
    disabled: set[int]
    errors: dict[int, float]  # port -> base input errors per second


def _hosts(prefix: str, count: int) -> list[str]:
    return [f"{prefix}{i:02d}" for i in range(1, count + 1)]


def _switch_plan(hostname: str) -> _SwitchPlan:
    name = hostname.upper()
    if name == "HO-SR-SW01":
        return _SwitchPlan(
            model="Cisco CBS350-48T-4G",
            ports=48,
            name_fmt="GE{n}",
            access=_hosts("HO-R1-PC", 25) + _hosts("HO-R3-PC", 15),
            extra={41: ("Accounts printer", "HO-R1-PRN01")},
            behind={},
            neighbor={47: "HO-SR-SW02"},
            wan={48: "HO-FGT-01"},
            disabled={45, 46},
            errors={},
        )
    if name == "HO-SR-SW02":
        return _SwitchPlan(
            model="Cisco CBS350-48T-4G",
            ports=48,
            name_fmt="GE{n}",
            access=[rdp_server_name(n) for n in range(1, RDP_SERVER_COUNT + 1)]
            + ["HO-SR-FS01", "HO-SR-APP01"]
            + _hosts("HO-R2-PC", 25),
            extra={},
            behind={},
            neighbor={48: "HO-SR-SW01"},
            wan={},
            disabled=set(),
            errors={21: 3.5},  # HO-SR-FS01: a bad patch cable
        )
    code = name.split("-")[0]
    rooms = next((r for c, _n, _ho, r in LAYOUT if c == code), [])
    if name.endswith("-R1-SW01") and rooms:
        first, *others = rooms
        behind = {
            20 + i: [*_hosts(f"{code}-{rc}-PC", cnt), f"{code}-{rc}-PRN01"] for i, (rc, _, cnt) in enumerate(others)
        }
        return _SwitchPlan(
            model="D-Link DGS-1210-24",
            ports=24,
            name_fmt="Port {n}",
            access=_hosts(f"{code}-{first[0]}-PC", first[2]),
            extra={},
            behind=behind,
            neighbor={},
            wan={24: f"{code}-FGT-01"},
            disabled={22, 23},
            errors={},
        )
    return _SwitchPlan("Managed switch", 24, "Port {n}", [], {}, {}, {}, {24: "gateway"}, set(), {})


def _fake_mac(*parts: object) -> str:
    raw = hashlib.blake2b("|".join(str(p) for p in parts).encode(), digest_size=6).digest()
    first = (raw[0] & 0xFC) | 0x02  # locally administered, unicast
    return ":".join(f"{b:02X}" for b in bytes([first]) + raw[1:])


def _macs_of(d: Device | None) -> list[str]:
    if d is None:
        return []
    out = []
    for entry in d.ips or []:
        mac = str(entry.get("mac") or "").replace("-", ":").upper() if isinstance(entry, dict) else ""
        if len(mac) == 17 and mac not in out:
            out.append(mac)
    return out[:1]  # the NIC that is cabled to this switch


def _demo_switch(sw: Device, by_name: dict[str, Device], ts: float) -> SwitchLive:
    plan = _switch_plan(sw.hostname)
    sw_online = _is_online(sw.hostname, "switch", ts)
    attached: dict[int, tuple[str, str | None]] = {i + 1: ("", h) for i, h in enumerate(plan.access)}
    attached.update(plan.extra)
    ports: list[SwitchPortLive] = []
    for n in range(1, plan.ports + 1):
        p = SwitchPortLive(index=n, name=plan.name_fmt.format(n=n))
        key = f"{sw.hostname}:{n}"
        if n in plan.disabled:
            p.admin_up = False
            ports.append(p)
            continue
        dev: Device | None = None
        up = False
        if n in plan.wan:
            p.alias = f"Uplink to {plan.wan[n]}"
            up = True
            p.macs = [_fake_mac(plan.wan[n], k) for k in range(6)]
        elif n in plan.neighbor:
            p.alias = f"Link to {plan.neighbor[n]}"
            p.neighbor, p.neighbor_is_switch = plan.neighbor[n], True
            up = True
            p.macs = [_fake_mac(plan.neighbor[n], "self")]
        elif n in plan.behind:
            behind = [by_name.get(h.upper()) for h in plan.behind[n]]
            p.alias = "Unmanaged switch"
            up = True
            p.macs = [m for d in behind if d is not None and _is_online(d.hostname, d.type, ts) for m in _macs_of(d)]
        elif n in attached:
            alias, host = attached[n]
            dev = by_name.get(host.upper()) if host else None
            p.alias = alias or (dev.hostname if dev is not None and dev.type in ("server", "rdp_server") else "")
            up = dev is not None and _is_online(dev.hostname, dev.type, ts)
            p.macs = _macs_of(dev) if up else []
        up = up and sw_online
        p.oper_up = up
        if not up:
            p.macs = []
            ports.append(p)
            continue
        slow = dev is not None and dev.type in ("pc", "rdp_client") and _h(dev.hostname, "nic100") < 0.15
        p.speed_mbps = 100 if slow else 1000
        if dev is not None:
            p.rx_bps = _net(dev.hostname, dev.type, ts, "tx")
            p.tx_bps = _net(dev.hostname, dev.type, ts, "rx")
        else:
            p.rx_bps = round(max(0.0, _wave(key + "rx", ts, 18e6, 8e6, 1800)))
            p.tx_bps = round(max(0.0, _wave(key + "tx", ts, 6e6, 3e6, 1800)))
        base = plan.errors.get(n)
        p.errors_in = round(_clamp(_wave(key + "err", ts, base, base * 0.5), 0.2, 50), 2) if base else 0.0
        p.errors_out = 0.0
        ports.append(p)
    return SwitchLive(
        model=plan.model,
        uptime_seconds=int(86400 * (20 + 60 * _h(sw.hostname, "up")) + ts % 86400) if sw_online else None,
        ports=ports,
    )


def _processes(client: str, ts: float) -> list[LiveProcess]:
    b = _bucket(ts, 300)
    procs = [LiveProcess("explorer.exe", None, round(_h(client, "ex", b) * 2, 1), 60.0 + round(_h(client, "exm") * 40))]
    if _h(client, "tally") < 0.7:
        procs.append(
            LiveProcess(
                "Tally.exe",
                "TallyPrime - Gateway of Tally",
                round(_h(client, "tc", b) * 12, 1),
                180.0 + round(_h(client, "tm") * 120),
            )
        )
    if _h(client, "chrome") < 0.6:
        procs.append(
            LiveProcess(
                "chrome.exe",
                "GST Portal - Google Chrome",
                round(_h(client, "cc", b) * 8, 1),
                350.0 + round(_h(client, "cm") * 400),
            )
        )
    if _h(client, "excel") < 0.4:
        procs.append(
            LiveProcess(
                "EXCEL.EXE",
                "Stock Report.xlsx - Excel",
                round(_h(client, "xc", b) * 5, 1),
                120.0 + round(_h(client, "xm") * 150),
            )
        )
    if _h(client, "word") < 0.2:
        procs.append(
            LiveProcess(
                "WINWORD.EXE",
                "Quotation.docx - Word",
                round(_h(client, "wc", b) * 3, 1),
                90.0 + round(_h(client, "wm") * 80),
            )
        )
    return procs


# ---- Demo users and their resources (orbit.users) ------------------------------------------------
# RDP servers: the branch clients' sessions (3-5 per server), with Tally / Excel / Chrome loads and one
# "heavy" user per server. PCs: the console user, sometimes nobody, sometimes a disconnected second user.
# Servers: a disconnected administrator, now and then an IT admin working over RDP.

USER_TYPES = ("pc", "rdp_client", "server", "shared_pc")
_Apps = list[tuple[str, int, float, float, str | None]]  # name, process count, cpu %, MB, window title


@dataclass
class _PlannedSession:
    session_id: int
    username: str
    state: str
    logon_ts: float
    idle: int | None
    client_name: str | None = None
    client_ip: str | None = None


def _rdp_plan(ts: float, wanted: set[str]) -> dict[str, list[_PlannedSession]]:
    """RDP server hostname (upper case) -> the branch clients' sessions on it right now."""
    out: dict[str, list[_PlannedSession]] = {name: [] for name in wanted}
    for k, (client, ip) in enumerate(branch_clients()):
        name = rdp_server_name(k % RDP_SERVER_COUNT + 1)
        if name not in out or not _is_online(client, "rdp_client", ts):
            continue
        rotating = _h(client, "rot") < 0.3
        period = 7200 if rotating else 43200
        start = _bucket(ts, period) * period
        logon_ts = min(start + _h(client, "logon", start) * period * 0.2, ts - 120)
        r = _h(client, "state", _bucket(ts, 300))
        if r < 0.72:
            state, idle = "active", int(_h(client, "i", _bucket(ts, 60)) * 50)
        elif r < 0.92:
            state, idle = "idle", 300 + int(_h(client, "i2", _bucket(ts, 300)) * 3000)
        else:
            state, idle = "disconnected", 600 + int(_h(client, "i3", _bucket(ts, 300)) * 3000)
        sid = 2 + int(_h(client, "sid", start) * 250)
        while any(p.session_id == sid for p in out[name]):  # Windows never gives two sessions one id
            sid += 1
        out[name].append(
            _PlannedSession(
                session_id=sid,
                username=user_for(client),
                state=state,
                logon_ts=float(int(logon_ts)),
                idle=idle,
                client_name=client,
                client_ip=ip,
            )
        )
    return out


def _pc_boot_ts(hostname: str, ts: float) -> float:
    """Same boot time as DemoProvider.device_live uses for PCs."""
    day_start = _bucket(ts, 86400) * 86400 + 2.5 * 3600
    day = datetime.fromtimestamp(day_start, UTC).date()
    boot = day_start + int(_h(hostname, "bm", day) * 40) * 60
    return boot - 86400 if boot > ts else boot


def _pc_user_plan(hostname: str, dtype: str, ts: float) -> list[_PlannedSession]:
    # The demo shared PC keeps its users when an admin types it "PC" by mistake (as happened on the live office).
    if dtype == "shared_pc" or hostname == DEMO_SHARED_PC:
        # A Windows Server desktop: the person at the desk plus two colleagues over RDP.
        day = _bucket(ts, 86400) * 86400 + 3 * 3600
        start = day if day < ts - 600 else day - 86400
        return [
            _PlannedSession(1, user_for(hostname), "active", start, int(_h(hostname, "i0", _bucket(ts, 60)) * 40)),
            _PlannedSession(
                3,
                "pankaj.ho",
                "active",
                start + 900,
                int(_h(hostname, "i1", _bucket(ts, 60)) * 60),
                client_name="HO-R3-PC02",
                client_ip="192.168.5.71",
            ),
            _PlannedSession(
                5,
                "sujeet.ho",
                "idle",
                start + 1800,
                1200 + int(_h(hostname, "i2", _bucket(ts, 300)) * 600),
                client_name="HO-R3-PC03",
                client_ip="192.168.5.72",
            ),
        ]
    if dtype == "server":
        admin_logon = ts - 86400 * (2 + int(_h(hostname, "adm") * 6)) - 3600
        plan = [
            _PlannedSession(
                2, "administrator", "disconnected", admin_logon, 3600 * (5 + int(_h(hostname, "admi") * 40))
            )
        ]
        if _h(hostname, "itadmin", _bucket(ts, 3600)) < 0.4:
            plan.append(
                _PlannedSession(
                    3,
                    "it.admin",
                    "active",
                    ts - 600 - int(_h(hostname, "itl", _bucket(ts, 3600)) * 2400),
                    int(_h(hostname, "iti", _bucket(ts, 60)) * 90),
                    client_name="HO-R3-PC01",
                    client_ip="192.168.5.60",
                )
            )
        return plan
    if _h(hostname, "nouser", _bucket(ts, 3600)) < 0.07:
        return []  # at the login screen / locked out
    boot = _pc_boot_ts(hostname, ts)
    idle = int(_h(hostname, "idle", _bucket(ts, 300)) ** 3 * 1800)  # matches last_input_at in device_live
    plan = [
        _PlannedSession(
            1,
            user_for(hostname),
            "idle" if idle > 900 else "active",
            min(boot + 60 + int(_h(hostname, "lg", int(boot)) * 600), ts - 60),
            idle,
        )
    ]
    if _h(hostname, "second", _bucket(ts, 6 * 3600)) < 0.1:
        prefix = hostname.split("-")[0].lower()
        other = FIRST_NAMES[(FIRST_NAMES.index(user_for(hostname).split(".")[0]) + 7) % len(FIRST_NAMES)]
        logon = min(boot + 300 + int(_h(hostname, "lg2", int(boot)) * 1200), ts - 3600)
        plan.append(_PlannedSession(2, f"{other}.{prefix}", "disconnected", logon, int(max(600.0, ts - logon - 1800))))
    return plan


def _machine(d: Device) -> tuple[int, float]:
    hw = d.hardware if isinstance(d.hardware, dict) else {}
    cores = int(hw.get("cpu_cores") or 0) or (16 if d.type in ("server", "rdp_server") else 4)
    ram_gb = float(hw.get("ram_gb") or 0) or (64.0 if d.type in ("server", "rdp_server") else 8.0)
    return cores, ram_gb * 1024


def _app_count(name: str, key: str) -> int:
    n = name.lower()
    if n.startswith("chrome") or n.startswith("msedge"):
        return 8 + int(_h(key, "chn") * 16)
    if n.startswith("ms-teams"):
        return 6
    return 1


def _app_conns(name: str, key: str, b: int) -> int:
    n = name.lower()
    if n.startswith("chrome") or n.startswith("msedge"):
        return 6 + int(_h(key, "cc", b) * 26)
    if n.startswith(("outlook", "ms-teams", "anydesk")):
        return 2 + int(_h(key, "oc", b) * 5)
    if n.startswith(("tally", "mstsc")):
        return 1 + int(_h(key, "tc", b) * 2)
    return 0


def _make_user(p: _PlannedSession, apps: _Apps, key: str, ts: float, gpu: bool, heavy: bool = False) -> LiveUser:
    b = _bucket(ts, 300)
    disc = p.state == "disconnected"
    sys_cpu = 0.0 if disc else round(_h(key, "sys", b) * 0.6, 1)
    sys_mem = 140.0 + round(_h(key, "sysm") * 120)
    activity = {"active": 1.0, "idle": 0.2}.get(p.state, 0.05) * (3.5 if heavy else 1.0)
    gpu_pct: float | None = None
    if gpu:
        gpu_pct = (
            0.0 if disc else round(_h(key, "gpu", b) * (6.0 if p.state == "active" else 0.5) * (3 if heavy else 1), 1)
        )
    top = sorted(apps, key=lambda a: (-a[2], -a[3]))[:8]
    return LiveUser(
        session_id=p.session_id,
        username=p.username,
        state=p.state,
        logon_at=datetime.fromtimestamp(int(p.logon_ts), UTC),
        domain=None,
        client_name=p.client_name,
        client_ip=p.client_ip,
        idle_seconds=p.idle,
        cpu_pct=round(sum(a[2] for a in apps) + sys_cpu, 1),
        mem_mb=round(sum(a[3] for a in apps) + sys_mem, 1),
        process_count=sum(a[1] for a in apps) + 14 + int(_h(key, "pc") * 10),
        disk_read_bps=float(round(_h(key, "rd", b) * 900_000 * activity + 4_000)),
        disk_write_bps=float(round(_h(key, "wr", b) * 350_000 * activity + 1_500)),
        gpu_pct=gpu_pct,
        connections=sum(_app_conns(a[0], key, b) for a in apps) if not disc else int(_h(key, "dc", b) * 3),
        top_apps=[LiveApp(name=a[0], count=a[1], cpu_pct=a[2], mem_mb=a[3]) for a in top],
        processes=[LiveProcess(a[0], a[4], a[2], a[3]) for a in sorted(apps, key=lambda a: -a[3])],
        # As Windows names them: the machine's own screen, a Remote Desktop connection, none while disconnected.
        station=None if disc else (f"RDP-Tcp#{p.session_id}" if p.client_name else "Console"),
        # Trading desks have 2 to 4 screens (a stable guess per session).
        screens=[LiveScreen(w=1920, h=1080, primary=i == 0) for i in range(2 + int(_h(key, "scr") * 3))],
    )


def _fit(users: list[LiveUser], cpu_cap: float, mem_cap: float) -> None:
    """Scale the users down so together they never use more than the machine does."""
    cpu_sum = sum(u.cpu_pct or 0 for u in users)
    mem_sum = sum(u.mem_mb or 0 for u in users)
    fc = cpu_cap / cpu_sum if cpu_sum > cpu_cap > 0 else 1.0
    fm = mem_cap / mem_sum if mem_sum > mem_cap > 0 else 1.0
    if fc == 1.0 and fm == 1.0:
        return
    for u in users:
        u.cpu_pct = round((u.cpu_pct or 0) * fc, 1)
        u.mem_mb = round((u.mem_mb or 0) * fm, 1)
        for a in u.top_apps:
            a.cpu_pct = round((a.cpu_pct or 0) * fc, 1)
            a.mem_mb = round((a.mem_mb or 0) * fm, 1)
        for pr in u.processes:
            pr.cpu_pct = round((pr.cpu_pct or 0) * fc, 1)
            pr.mem_mb = round((pr.mem_mb or 0) * fm, 1)


def _rdp_server_users(server: Device, planned: list[_PlannedSession], now: datetime) -> LiveUsers:
    ts = now.timestamp()
    b = _bucket(ts, 300)
    cores, mem_total = _machine(server)
    active = [p for p in planned if p.state == "active"]
    heavy = max(active, key=lambda p: _h(p.client_name, "heavy", _bucket(ts, 3600))) if active else None
    users: list[LiveUser] = []
    for p in planned:
        key = p.client_name or p.username
        scale = {"active": 1.0, "idle": 0.15}.get(p.state, 0.02)
        apps: _Apps = [
            (pr.name, _app_count(pr.name, key), round((pr.cpu_pct or 0) * scale, 1), pr.mem_mb or 0.0, pr.title)
            for pr in _processes(key, ts)
        ]
        if p is heavy:
            # One user per server is clearly the busiest: a big Chrome dashboard plus a large Excel file.
            apps = [a for a in apps if not a[0].lower().startswith(("chrome", "excel"))]
            apps.append(
                (
                    "chrome.exe",
                    24 + int(_h(key, "hc") * 8),  # more Chrome processes than any normal user (max 23)
                    round(14 + _h(key, "hcc", b) * 12, 1),
                    1800.0 + round(_h(key, "hcm") * 900),
                    "Sales dashboard - Google Chrome",
                )
            )
            apps.append(
                (
                    "EXCEL.EXE",
                    1,
                    round(5 + _h(key, "hxc", b) * 6, 1),
                    650.0 + round(_h(key, "hxm") * 500),
                    "Yearly Stock.xlsx - Excel",
                )
            )
        users.append(_make_user(p, apps, key, ts, gpu=False, heavy=p is heavy))
    used_mb = _ram(server.hostname, "rdp_server", ts) / 100 * mem_total
    _fit(users, _cpu(server.hostname, "rdp_server", ts) * 0.9, used_mb * 0.85)
    return LiveUsers(
        cpu_count=cores, mem_total_mb=mem_total, gpu_available=False, collected_at=now, users=users, cpu_window_s=60.0
    )


def _pc_apps(hostname: str, dtype: str, ts: float) -> _Apps:
    b = _bucket(ts, 300)
    apps: _Apps = [("explorer", 1, 0.3, 80.0 + round(_h(hostname, "exm") * 60), None)]
    if dtype == "rdp_client":
        apps.append(("mstsc", 1, 2.0, 70.0 + round(_h(hostname, "msm") * 40), "Remote Desktop Connection"))
    if _h(hostname, "chrome") < 0.8:
        apps.append(
            ("chrome", _app_count("chrome", hostname), 5.0, 600.0 + round(_h(hostname, "chm") * 1200), "Google Chrome")
        )
    if "-R1-" in hostname:
        apps.append(("tally", 1, 3.0, 160.0 + round(_h(hostname, "tlm") * 140), "TallyPrime - Gateway of Tally"))
    if _h(hostname, "excel") < 0.5:
        apps.append(("EXCEL", 1, 1.5, 140.0 + round(_h(hostname, "xlm") * 260), "Stock Report.xlsx - Excel"))
    if _h(hostname, "outlook") < 0.4:
        apps.append(("OUTLOOK", 1, 0.8, 180.0 + round(_h(hostname, "olm") * 170), "Inbox - Outlook"))
    if _h(hostname, "teams") < 0.3:
        apps.append(("ms-teams", 6, 2.5, 420.0 + round(_h(hostname, "tmm") * 280), "Microsoft Teams"))
    if _h(hostname, "anydesk") < 0.05:
        apps.append(("AnyDesk", 2, 0.2, 45.0, None))
    # Vary the CPU mix every 5 minutes.
    return [(n, c, round(cpu * (0.4 + _h(hostname, n, b) * 1.2), 1), mem, t) for n, c, cpu, mem, t in apps]


def _pc_users(d: Device, now: datetime) -> LiveUsers:
    ts = now.timestamp()
    cores, mem_total = _machine(d)
    plan = _pc_user_plan(d.hostname, d.type, ts)
    is_server = d.type == "server"
    users: list[LiveUser] = []
    for p in plan:
        key = f"{d.hostname}:{p.session_id}"
        if is_server:
            apps: _Apps = [("explorer", 1, 0.1, 70.0, None), ("ServerManager", 1, 0.4, 150.0, "Server Manager")]
            if p.state == "active":
                apps.append(("mmc", 1, 0.8, 60.0, "Event Viewer"))
        elif p.session_id == 1:
            apps = _pc_apps(d.hostname, d.type, ts)
            if p.state == "idle":
                apps = [(n, c, round(cpu * 0.2, 1), mem, t) for n, c, cpu, mem, t in apps]
        else:  # disconnected second user: apps left open, almost no CPU
            apps = [
                ("explorer", 1, 0.0, 60.0, None),
                ("chrome", 9, 0.1, 320.0 + round(_h(key, "m") * 300), "Google Chrome"),
            ]
        users.append(_make_user(p, apps, key, ts, gpu=not is_server))
    used_mb = _ram(d.hostname, d.type, ts) / 100 * mem_total
    _fit(users, _cpu(d.hostname, d.type, ts) * 0.9, used_mb * 0.85)
    return LiveUsers(
        cpu_count=cores,
        mem_total_mb=mem_total,
        gpu_available=not is_server,
        collected_at=now,
        users=users,
        cpu_window_s=60.0,
    )
