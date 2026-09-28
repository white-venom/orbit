"""Network discovery: finds devices WITHOUT the Orbit agent and lists them as "Unknown device".

The Orbit VM sits behind NAT (VirtualBox), so it cannot see ARP tables or MAC addresses of the
office LANs. Discovery therefore uses routed probes only:

- ICMP echo (icmplib, unprivileged sockets; skipped when not available)
- fast TCP connect probes on a short port list, with a timeout and a concurrency limit
- reverse DNS and a NetBIOS name query (UDP 137) for hosts that answered (best effort)

A second, richer source is Zabbix network discovery (drule/dhost/dservice), read through the API
when Orbit runs with the Zabbix data source and a discovery rule exists.

Results: an answering IP that is not a known device's IP becomes a Device with type "unknown" and
state "pending" (key SCAN-<ip>). Known devices are only marked as seen. Pending unknown devices that
are not seen for 7 days are retired automatically.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import socket
import struct
import threading
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .models import Device, Event, Network
from .timeutil import iso, utcnow

log = logging.getLogger("orbit.discovery")

# Sensible TCP ports: SSH, Telnet, HTTP, MS-RPC, NetBIOS, HTTPS, SMB, LPD, RTSP, IPP, RDP, HTTP-alt, JetDirect.
TCP_PORTS: tuple[int, ...] = (22, 23, 80, 135, 139, 443, 445, 515, 554, 631, 3389, 8080, 9100)
PRINTER_PORTS = {515, 631, 9100}
WINDOWS_PORTS = {135, 139, 445, 3389}
WEB_PORTS = {80, 443, 8080, 8443}
RETIRE_AFTER = timedelta(days=7)
LARGE_PREFIX = 16  # /16 or larger needs ORBIT_DISCOVERY_ALLOW_LARGE=true
HOST_BATCH = 256
KINDS = ("printer", "windows", "camera", "network_device", "linux", "web_device", "unknown")


# ---- Data ---------------------------------------------------------------------------------


@dataclass
class HostFind:
    ip: str
    ports: set[int] = field(default_factory=set)
    icmp: bool = False
    hostname: str | None = None
    name_source: str | None = None  # dns | netbios | zabbix
    sources: set[str] = field(default_factory=set)  # probe | zabbix

    def merge(self, other: HostFind) -> None:
        self.ports |= other.ports
        self.icmp = self.icmp or other.icmp
        self.sources |= other.sources
        if not self.hostname and other.hostname:
            self.hostname, self.name_source = other.hostname, other.name_source


@dataclass
class ProbeOptions:
    ports: tuple[int, ...] = TCP_PORTS
    timeout: float = 0.6
    concurrency: int = 64
    icmp: bool = True
    names: bool = True


@dataclass
class ProbeResult:
    finds: list[HostFind]
    notes: list[str] = field(default_factory=list)


Prober = Callable[[list[str], ProbeOptions], ProbeResult]


@dataclass
class RunStats:
    id: str
    trigger: str  # schedule | manual
    started_at: datetime
    finished_at: datetime | None = None
    duration_seconds: float | None = None
    targets: list[str] = field(default_factory=list)
    hosts_probed: int = 0
    found: int = 0
    new: int = 0
    known: int = 0
    retired: int = 0
    errors: list[str] = field(default_factory=list)


# ---- Pure helpers ---------------------------------------------------------------------------


def guess_kind(ports: Iterable[int]) -> str:
    p = set(ports)
    if p & PRINTER_PORTS:
        return "printer"
    if p & WINDOWS_PORTS:
        return "windows"
    if 554 in p:
        return "camera"
    if 23 in p or (22 in p and p & WEB_PORTS):
        return "network_device"
    if 22 in p:
        return "linux"
    if p & WEB_PORTS:
        return "web_device"
    return "unknown"


def parse_cidr_list(raw: str) -> list[str]:
    return [c.strip() for c in raw.replace(";", ",").split(",") if c.strip()]


def expand_targets(
    cidrs: Iterable[str], max_hosts: int, allow_large: bool, private_only: bool = False
) -> tuple[list[str], list[str], list[str]]:
    """Return (host IPs, networks used, errors). IPv4 only; /16 or larger is skipped unless allowed;
    at most max_hosts addresses in total (overlapping networks are counted once).
    private_only skips public ranges (used for networks typed on the Networks page)."""
    ips: list[str] = []
    seen: set[str] = set()
    used: list[str] = []
    errors: list[str] = []
    capped = False
    for raw in cidrs:
        try:
            net = ipaddress.ip_network(raw.strip(), strict=False)
        except ValueError:
            errors.append(f"{raw}: not a valid network, skipped")
            continue
        if net.version != 4:
            errors.append(f"{net}: IPv6 is not scanned")
            continue
        if net.prefixlen <= LARGE_PREFIX and not allow_large:
            errors.append(f"{net}: /{net.prefixlen} is too large, skipped (set ORBIT_DISCOVERY_ALLOW_LARGE=true)")
            continue
        if net.is_loopback or net.is_multicast or net.is_unspecified or net.is_link_local:
            errors.append(f"{net}: not a LAN range, skipped")
            continue
        if private_only and not net.is_private:
            errors.append(f"{net}: public range, skipped (list it in ORBIT_DISCOVERY_SUBNETS to scan it)")
            continue
        if capped:
            errors.append(f"{net}: skipped, host limit of {max_hosts} reached")
            continue
        used.append(str(net))
        for host in net.hosts():
            s = str(host)
            if s in seen:
                continue
            if len(ips) >= max_hosts:
                capped = True
                errors.append(f"Host limit of {max_hosts} reached in {net}, the rest was skipped")
                break
            seen.add(s)
            ips.append(s)
    return ips, used, errors


NBSTAT_NAME = b"\x20" + b"CK" + b"AA" * 15 + b"\x00"  # "*" padded to 16 bytes, first-level encoded


def nbstat_query(tid: int) -> bytes:
    return struct.pack(">HHHHHH", tid & 0xFFFF, 0, 1, 0, 0, 0) + NBSTAT_NAME + struct.pack(">HH", 0x21, 1)


def parse_nbstat(data: bytes) -> str | None:
    """Computer name (unique name with suffix 0x00) from a NetBIOS node status response."""
    if len(data) < 57:
        return None
    count = data[56]
    off = 57
    for i in range(count):
        entry = data[off + 18 * i : off + 18 * (i + 1)]
        if len(entry) < 18:
            break
        name = entry[:15].decode("ascii", "ignore").strip().strip("\x00")
        suffix = entry[15]
        flags = int.from_bytes(entry[16:18], "big")
        if suffix == 0 and not flags & 0x8000 and name:
            return name
    return None


# ---- Default prober (async, runs in a worker thread) -------------------------------------------


async def _tcp_open(ip: str, port: int, timeout: float, sem: asyncio.Semaphore) -> bool:
    async with sem:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
        except (OSError, TimeoutError):
            return False
        writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(writer.wait_closed(), 1.0)
        return True


async def _icmp_alive(ips: list[str], opts: ProbeOptions, notes: list[str]) -> set[str]:
    try:
        from icmplib import async_multiping  # type: ignore[import-untyped]
    except ImportError:
        notes.append("ICMP skipped: icmplib is not installed")
        return set()
    try:
        hosts = await async_multiping(
            ips, count=1, timeout=opts.timeout, concurrent_tasks=opts.concurrency, privileged=False
        )
    except Exception as exc:  # noqa: BLE001 - SocketPermissionError, OSError...: ICMP is optional
        notes.append(f"ICMP skipped: {exc}")
        return set()
    return {h.address for h in hosts if h.is_alive}


async def _reverse_dns(ip: str, sem: asyncio.Semaphore) -> str | None:
    loop = asyncio.get_running_loop()
    async with sem:
        try:
            name, _ = await asyncio.wait_for(loop.getnameinfo((ip, 0), socket.NI_NAMEREQD), 1.5)
        except (OSError, TimeoutError):
            return None
    return name if name and name != ip else None


class _NbProtocol(asyncio.DatagramProtocol):
    def __init__(self, fut: asyncio.Future[bytes | None]) -> None:
        self.fut = fut

    def datagram_received(self, data: bytes, addr: Any) -> None:
        if not self.fut.done():
            self.fut.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self.fut.done():
            self.fut.set_result(None)


async def _netbios_name(ip: str, timeout: float, sem: asyncio.Semaphore) -> str | None:
    loop = asyncio.get_running_loop()
    async with sem:
        fut: asyncio.Future[bytes | None] = loop.create_future()
        try:
            transport, _ = await loop.create_datagram_endpoint(lambda: _NbProtocol(fut), remote_addr=(ip, 137))
        except OSError:
            return None
        try:
            transport.sendto(nbstat_query(uuid.uuid4().int))
            data = await asyncio.wait_for(fut, timeout)
        except (OSError, TimeoutError):
            return None
        finally:
            transport.close()
    return parse_nbstat(data) if data else None


async def probe_hosts_async(ips: list[str], opts: ProbeOptions) -> ProbeResult:
    notes: list[str] = []
    sem = asyncio.Semaphore(max(1, opts.concurrency))
    alive_icmp = await _icmp_alive(ips, opts, notes) if opts.icmp and ips else set()
    finds: dict[str, HostFind] = {}
    for i in range(0, len(ips), HOST_BATCH):
        batch = ips[i : i + HOST_BATCH]
        pairs = [(ip, port) for ip in batch for port in opts.ports]
        results = await asyncio.gather(*(_tcp_open(ip, port, opts.timeout, sem) for ip, port in pairs))
        for (ip, port), ok in zip(pairs, results, strict=True):
            if ok:
                finds.setdefault(ip, HostFind(ip=ip, sources={"probe"})).ports.add(port)
    for ip in alive_icmp:
        finds.setdefault(ip, HostFind(ip=ip, sources={"probe"})).icmp = True
    if opts.names and finds:
        order = list(finds)
        names = await asyncio.gather(*(_reverse_dns(ip, sem) for ip in order))
        for ip, name in zip(order, names, strict=True):
            if name:
                finds[ip].hostname, finds[ip].name_source = name, "dns"
        missing = [ip for ip in order if not finds[ip].hostname]
        nb = await asyncio.gather(*(_netbios_name(ip, opts.timeout, sem) for ip in missing))
        for ip, name in zip(missing, nb, strict=True):
            if name:
                finds[ip].hostname, finds[ip].name_source = name, "netbios"
    return ProbeResult(finds=list(finds.values()), notes=notes)


def default_prober(ips: list[str], opts: ProbeOptions) -> ProbeResult:
    return asyncio.run(probe_hosts_async(ips, opts))


# ---- Applying results to the database ------------------------------------------------------------


def _device_ips(d: Device) -> set[str]:
    out = {d.primary_ip} if d.primary_ip else set()
    for i in d.ips or []:
        if isinstance(i, dict) and i.get("ip"):
            out.add(str(i["ip"]))
    return out


def _discovery_info(d: Device) -> dict[str, Any]:
    hw = d.hardware if isinstance(d.hardware, dict) else {}
    info = hw.get("discovery")
    return dict(info) if isinstance(info, dict) else {}


def _set_discovery_info(d: Device, info: dict[str, Any]) -> None:
    hw = dict(d.hardware) if isinstance(d.hardware, dict) else {}
    hw["discovery"] = info
    d.hardware = hw  # new object so SQLAlchemy sees the change


def _is_open_unknown(d: Device) -> bool:
    return d.discovered_by == "scan" and d.state == "pending"


def _scan_fields(d: Device, f: HostFind, now: datetime) -> None:
    info = _discovery_info(d)
    info.update(
        {
            "kind": guess_kind(f.ports),
            "ports": sorted(f.ports),
            "icmp": f.icmp,
            "sources": sorted(f.sources),
            "name_source": f.name_source or info.get("name_source"),
            "last_found_at": iso(now),
        }
    )
    info.setdefault("first_found_at", iso(now))
    info.pop("auto_retired", None)
    _set_discovery_info(d, info)
    d.open_ports = [{"proto": "tcp", "port": p, "address": f.ip, "process": ""} for p in sorted(f.ports)]
    d.ips = [{"interface": "scan", "ip": f.ip, "prefix": 32, "mac": "", "gateway": None, "dhcp": False}]
    if f.hostname and (d.hostname in ("", d.primary_ip, f.ip)):
        d.hostname = f.hostname[:128]
    d.primary_ip = f.ip
    d.last_seen_at = now


def apply_finds(db: Session, finds: Iterable[HostFind], now: datetime, stats: RunStats) -> None:
    devices = list(db.scalars(select(Device).where(Device.state != "retired")).all())
    known: dict[str, Device] = {}
    for d in devices:
        if not _is_open_unknown(d):
            for ip in _device_ips(d):
                known.setdefault(ip, d)
    finds = list(finds)
    keys = [f"SCAN-{f.ip}" for f in finds]
    scan_rows = (
        {d.device_key: d for d in db.scalars(select(Device).where(Device.device_key.in_(keys))).all()} if keys else {}
    )
    # IPs an admin chose to ignore on the Pending page (whatever their key): never listed again. Their
    # "last seen" still moves, for the Ignored devices list.
    ignored: dict[str, Device] = {}
    for d in db.scalars(select(Device).where(Device.state == "retired", Device.discovered_by == "scan")).all():
        if d.primary_ip and _discovery_info(d).get("ignored"):
            ignored.setdefault(d.primary_ip, d)
    for f in finds:
        stats.found += 1
        kd = known.get(f.ip)
        if kd is not None:
            stats.known += 1
            if kd.last_seen_at is None or kd.last_seen_at < now:
                kd.last_seen_at = now
            continue
        hidden = ignored.get(f.ip)
        if hidden is not None:
            if hidden.last_seen_at is None or hidden.last_seen_at < now:
                hidden.last_seen_at = now
            continue
        key = f"SCAN-{f.ip}"
        d = scan_rows.get(key)
        if d is not None and d.state == "retired":
            if not _discovery_info(d).get("auto_retired"):
                continue  # removed by an admin: stays hidden
            d.state = "pending"
            d.retired_at = None
            _scan_fields(d, f, now)
            _new_device_event(db, d, f)
            stats.new += 1
            continue
        if d is None:
            d = Device(
                device_key=key,
                serial=key,
                hostname=(f.hostname or f.ip)[:128],
                type="unknown",
                state="pending",
                discovered_by="scan",
                primary_ip=f.ip,
                notes="Found by network scan",
                created_at=now,
            )
            db.add(d)
            _scan_fields(d, f, now)
            db.flush()
            scan_rows[key] = d
            _new_device_event(db, d, f)
            stats.new += 1
            continue
        _scan_fields(d, f, now)


def _new_device_event(db: Session, d: Device, f: HostFind) -> None:
    label = f"{f.hostname} ({f.ip})" if f.hostname else f.ip
    db.add(
        Event(
            at=utcnow(),
            severity="info",
            kind="new_device",
            title=f"Unknown device found on the network: {label}"[:255],  # DNS names can be long
            device_id=d.id,
        )
    )


def retire_unknowns(db: Session, now: datetime, stats: RunStats) -> None:
    """Retire pending unknown devices not seen for 7 days, and those whose IP now belongs to a
    known device (for example after the agent was installed)."""
    devices = list(db.scalars(select(Device).where(Device.state != "retired")).all())
    known_ips: dict[str, int] = {}
    for d in devices:
        if not _is_open_unknown(d):
            for ip in _device_ips(d):
                known_ips.setdefault(ip, d.id)
    cutoff = now - RETIRE_AFTER
    for d in devices:
        if not _is_open_unknown(d):
            continue
        info = _discovery_info(d)
        seen = d.last_seen_at or d.created_at
        if d.primary_ip and d.primary_ip in known_ips:
            info["superseded_by"] = known_ips[d.primary_ip]
        elif seen is None or seen >= cutoff:
            continue
        info["auto_retired"] = True
        _set_discovery_info(d, info)
        d.state = "retired"
        d.retired_at = now
        stats.retired += 1


# ---- Runner ---------------------------------------------------------------------------------------


def _zabbix_finds(client: Any) -> list[HostFind]:
    from .providers.zabbix import read_discovery

    return [
        HostFind(
            ip=h.ip,
            ports=set(h.ports or ()),
            icmp=h.icmp,
            hostname=h.dns or None,
            name_source="zabbix" if h.dns else None,
            sources={"zabbix"},
        )
        for h in read_discovery(client)
    ]


class DiscoveryRunner:
    """Holds the discovery status and makes sure only one run happens at a time."""

    def __init__(
        self,
        settings: Settings,
        factory: sessionmaker[Session],
        prober: Prober | None = None,
        zabbix_client: Any = None,
    ) -> None:
        self.settings = settings
        self.factory = factory
        self.prober: Prober = prober or default_prober
        self.zabbix_client = zabbix_client
        self._lock = threading.Lock()
        self.current: RunStats | None = None
        self.last: RunStats | None = None
        self.next_run_at: datetime | None = None

    @property
    def enabled(self) -> bool:
        return self.settings.discovery_enabled

    @property
    def sources(self) -> list[str]:
        return ["probe"] + (["zabbix"] if self.zabbix_client is not None else [])

    def options(self) -> ProbeOptions:
        s = self.settings
        return ProbeOptions(timeout=max(50, s.discovery_timeout_ms) / 1000, concurrency=max(1, s.discovery_concurrency))

    def target_cidrs(self, db: Session) -> list[str]:
        configured = parse_cidr_list(self.settings.discovery_subnets)
        if configured:
            return configured
        return list(db.scalars(select(Network.cidr).order_by(Network.id)).all())

    def try_start(self, trigger: str) -> RunStats | None:
        """Claim the run slot. None when a run is already going."""
        if not self._lock.acquire(blocking=False):
            return None
        self.current = RunStats(id=uuid.uuid4().hex[:12], trigger=trigger, started_at=utcnow())
        return self.current

    def execute(self, stats: RunStats) -> RunStats:
        """Do the run claimed by try_start, then release the slot."""
        try:
            self._run(stats)
        except Exception as exc:
            log.exception("discovery run failed")
            # The details (possibly SQL or file paths) stay in the server log; the page shows the error type.
            stats.errors.append(f"Run failed ({type(exc).__name__}); details are in the Orbit server log")
        finally:
            stats.finished_at = utcnow()
            stats.duration_seconds = round((stats.finished_at - stats.started_at).total_seconds(), 2)
            self.last = stats
            self.current = None
            self._lock.release()
        log.info(
            "discovery %s: %s probed, %s found, %s new, %s retired, %s errors",
            stats.id,
            stats.hosts_probed,
            stats.found,
            stats.new,
            stats.retired,
            len(stats.errors),
        )
        return stats

    def run(self, trigger: str = "manual") -> RunStats | None:
        stats = self.try_start(trigger)
        return self.execute(stats) if stats else None

    def _run(self, stats: RunStats) -> None:
        with self.factory() as db:
            ips, used, errors = expand_targets(
                self.target_cidrs(db),
                max(1, self.settings.discovery_max_hosts),
                self.settings.discovery_allow_large,
                # Only an operator-set ORBIT_DISCOVERY_SUBNETS may include public ranges; networks added in
                # the UI can't point the scanner at the internet.
                private_only=not parse_cidr_list(self.settings.discovery_subnets),
            )
            stats.targets, stats.errors = used, list(errors)
            finds: dict[str, HostFind] = {}
            if ips:
                stats.hosts_probed = len(ips)
                try:
                    result = self.prober(ips, self.options())
                    stats.errors.extend(result.notes)
                    for f in result.finds:
                        finds.setdefault(f.ip, HostFind(ip=f.ip)).merge(f)
                except Exception as exc:
                    log.exception("discovery probe failed")
                    stats.errors.append(f"Probe failed ({type(exc).__name__}); details are in the Orbit server log")
            elif not used:
                stats.errors.append(
                    "No networks to scan. Add networks on the Networks page or set ORBIT_DISCOVERY_SUBNETS."
                )
            if self.zabbix_client is not None:
                try:
                    for f in _zabbix_finds(self.zabbix_client):
                        finds.setdefault(f.ip, HostFind(ip=f.ip)).merge(f)
                except Exception as exc:  # noqa: BLE001 - Zabbix down must not stop the probe results
                    log.warning("zabbix discovery not read: %s", exc)
                    stats.errors.append(f"Zabbix discovery not read: {exc}")
            now = utcnow()
            apply_finds(db, finds.values(), now, stats)
            if stats.found > 0:  # a broken run must not retire everything
                retire_unknowns(db, now, stats)
            db.commit()

    def status(self) -> dict[str, Any]:
        cur = self.current
        return {
            "enabled": self.enabled,
            "running": cur is not None,
            "interval_minutes": self.settings.discovery_interval_minutes,
            "sources": self.sources,
            "next_run_at": self.next_run_at if self.enabled else None,
            "current_run": {"id": cur.id, "trigger": cur.trigger, "started_at": cur.started_at} if cur else None,
            "last_run": self.last,
        }


def build_runner(settings: Settings, factory: sessionmaker[Session], provider: Any) -> DiscoveryRunner:
    client = getattr(provider, "client", None) if getattr(provider, "name", "") == "zabbix" else None
    return DiscoveryRunner(settings, factory, zabbix_client=client)


async def discovery_loop(runner: DiscoveryRunner, first_delay: float = 60.0) -> None:
    """Scheduled runs every ORBIT_DISCOVERY_INTERVAL_MINUTES. Never overlaps with another run."""
    interval = max(5, runner.settings.discovery_interval_minutes) * 60
    runner.next_run_at = utcnow() + timedelta(seconds=first_delay)
    await asyncio.sleep(first_delay)
    while True:
        stats = runner.try_start("schedule")
        if stats is not None:
            await asyncio.to_thread(runner.execute, stats)
        runner.next_run_at = utcnow() + timedelta(seconds=interval)
        await asyncio.sleep(interval)
