"""Deterministic demo data. Values change slowly with time buckets so the UI looks alive but stable."""

from __future__ import annotations

import hashlib
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from ..models import Device, Firewall, Line
from ..timeutil import utcnow
from .base import (
    RANGE_SECONDS,
    RANGE_STEP,
    DeviceLive,
    FirewallLive,
    FirewallTest,
    LineLive,
    LiveProcess,
    LiveSession,
    Points,
    Provider,
    StaticIpCheck,
    WanLive,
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
WARNING_FIREWALL_NAME = "HO-SOPHOS-01"
BRANCH_SUBNET = {"BR1": "10.10.1", "BR2": "10.10.2", "BR3": "10.10.3"}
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
    if dtype == "server":
        return True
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
            live.cpu_pct = _cpu(d.hostname, d.type, ts)
            live.ram_pct = _ram(d.hostname, d.type, ts)
            live.rx_bps = _net(d.hostname, d.type, ts, "rx")
            live.tx_bps = _net(d.hostname, d.type, ts, "tx")
            day_start = datetime.fromtimestamp(_bucket(ts, 86400) * 86400, UTC) + timedelta(hours=2, minutes=30)
            if d.type in ("server", "rdp_server"):
                boot = day_start - timedelta(
                    days=3 + int(_h(d.hostname, "boot") * 20), minutes=int(_h(d.hostname, "bm") * 300)
                )
            else:
                boot = day_start + timedelta(minutes=int(_h(d.hostname, "bm", day_start.date()) * 40))
                if boot > now:
                    boot -= timedelta(days=1)
            live.uptime_seconds = int((now - boot).total_seconds())
            if d.type in ("pc", "rdp_client"):
                live.logged_in_user = user_for(d.hostname)
                live.last_input_at = now - timedelta(seconds=int(_h(d.hostname, "idle", _bucket(ts, 300)) ** 3 * 1800))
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
        now = self._now()
        ts = now.timestamp()
        by_name = {s.hostname.upper(): s for s in servers}
        out: dict[int, list[LiveSession]] = {}
        for s in servers:
            if _is_online(s.hostname, "rdp_server", ts):
                out[s.id] = []
        for k, (client, ip) in enumerate(branch_clients()):
            server = by_name.get(rdp_server_name(k % RDP_SERVER_COUNT + 1))
            if server is None or server.id not in out:
                continue
            if not _is_online(client, "rdp_client", ts):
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
            out[server.id].append(
                LiveSession(
                    session_id=2 + int(_h(client, "sid", start) * 250),
                    username=user_for(client),
                    state=state,
                    logon_at=datetime.fromtimestamp(int(logon_ts), UTC),
                    client_name=client,
                    client_ip=ip,
                    idle_seconds=idle,
                    processes=_processes(client, ts) if state != "disconnected" else [],
                )
            )
        return out

    # ---- lines ----------------------------------------------------------------------
    def line_live(self, lines: list[Line]) -> dict[int, LineLive]:
        ts = self._now().timestamp()
        out: dict[int, LineLive] = {}
        for ln in lines:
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
            saved = self._now
            self._now = lambda: datetime.fromtimestamp(ts, UTC)
            try:
                lv = self.line_live([line])[line.id]
            finally:
                self._now = saved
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

    def test_firewall(self, firewall: Firewall, snmp: dict[str, Any] | None, api_token: str | None) -> FirewallTest:
        return FirewallTest(snmp_ok=True, api_ok=True, message="Demo mode: no real connection was made.")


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
