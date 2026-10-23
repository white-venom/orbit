"""Network discovery: finds devices WITHOUT the Orbit agent and lists them as "Unknown device".

Sources (ORBIT_DISCOVERY_SOURCES, comma separated; default "agents"):

- **agents** (zabbix mode): the IPv4 neighbour (ARP) tables that the approved PCs with the Orbit agent report
  (item orbit.neighbors, agent 0.2.4, every 15 minutes). Every PC sees the devices on its own LANs with their MAC
  address, so this works although the Orbit VM sits behind VirtualBox NAT. A MAC seen by several PCs counts once;
  the MAC or IP of a known device only marks that device as seen. Tables older than the max age are not read.
- **active**: routed probes from the Orbit VM (ICMP echo, fast TCP connects on a short port list, reverse DNS and a
  NetBIOS name query), plus Zabbix network discovery rules (drule/dhost/dservice) when a rule exists. Behind
  VirtualBox NAT the NAT engine completes the TCP handshake (and may answer ICMP) for addresses that don't exist, so
  almost every address seems to answer: the live run 9e9de74d0a80 (2026-09-30) "found" 490 of 508 addresses. A
  sanity guard marks such a network unreliable and adds nothing from it. Off by default.

Results: a find that is not a known device becomes a Device with type "unknown" and state "pending": key
SCAN-<MAC> when the MAC is known (agents), else SCAN-<ip>. Pending unknown devices not seen for
ORBIT_DISCOVERY_MAX_AGE_DAYS (7) are retired automatically and come back when seen again. One removed by an admin
stays hidden; one ignored on the Pending page stays hidden by its IP (and its MAC).

Flood guard (security review B9: one PC's table, or values sent in its name, must not fill the Pending page):
- A new MAC becomes a Pending row only when two PCs list it, or when a PC's later table lists it again. The first
  sighting (the table time) is kept in app_settings "discovery.first_seen" (pruned after FIRST_SEEN_KEEP, at most
  FIRST_SEEN_MAX entries, at most FIRST_SEEN_PER_AGENT new ones per PC and run), so a restart doesn't reset it.
- At most MAX_NEW_PER_AGENT new rows per reporting PC and MAX_NEW_PER_RUN per run (revived rows included); the rest
  wait for the next run. The run notes count both.
- Unknown devices retired automatically more than DELETE_RETIRED_AFTER ago are deleted when nobody touched them (the
  purge command's rules, app/discovery_cli.py) and no PC lists them any more.
- A neighbour entry never moves "last seen" of an agent PC or another known device (they have their own data); only
  of the devices discovery found itself. The VM's own probe still may.

Neighbour states: "reachable" = confirmed within about the last minute; "stale" = learned earlier, not confirmed
since (Windows keeps stale entries until its cache is full or the PC restarts, so a device that left can linger in
a server's table); "permanent" = a static entry. Only a reachable entry proves the device is there now: it moves
last_seen_at. A device known only from stale or static entries is listed with the time it was first reported and
drops out after the max age unless some PC confirms it; a stale entry never brings a retired device back.

Run history: the last RUN_HISTORY_KEEP runs are kept in app_settings (key "discovery.runs"), so the dashboard shows
the last run after a restart and `python -m app.discovery_cli` can find a run's time window.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import re
import socket
import struct
import threading
import uuid
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from . import access_history
from .agent_networks import vbox_nat_networks
from .config import Settings
from .models import AppSetting, AuditLog, Device, Event, Firewall, Network
from .timeutil import iso, parse_ts, utcnow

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

SOURCE_AGENTS = "agents"
SOURCE_ACTIVE = "active"
_SOURCE_WORDS = {
    "agents": SOURCE_AGENTS,
    "agent": SOURCE_AGENTS,
    "neighbors": SOURCE_AGENTS,
    "neighbours": SOURCE_AGENTS,
    "arp": SOURCE_AGENTS,
    "active": SOURCE_ACTIVE,
    "probe": SOURCE_ACTIVE,
    "scan": SOURCE_ACTIVE,
}

KEY_NEIGHBORS = "orbit.neighbors"
NEIGHBOR_STATES = ("reachable", "stale", "permanent")
MAX_NEIGHBORS_PER_AGENT = 1024
MAX_IPS_PER_MAC = 8
MAX_SEEN_BY = 5
SCAN_NOTE = "Found by network scan"
AGENT_NOTE = "Found in the network neighbour (ARP) tables of PCs with the Orbit agent"

# Sanity guard for the active probe: the answers of one network are not believed when
UNRELIABLE_MIN_PROBED = 32  # ... at least this many addresses were probed and
UNRELIABLE_MAX_RATE = 0.6  # ... more than this share of them answered,
UNRELIABLE_SAME_PORTS_MIN = 8  # ... or every probed address (at least this many) answered on the same ports,
UNRELIABLE_ALL_PORTS_MIN = 4  # ... or at least this many answered, each on every probed port.
NAT_REASON = (
    "Almost every address answered. The Orbit VM sits behind VirtualBox NAT, which answers for addresses that "
    "don't exist, so this scan can't tell real devices apart."
)

RUN_HISTORY_KEY = "discovery.runs"
RUN_HISTORY_KEEP = 20

# Flood guard (security review B9), see the module docstring.
MAX_NEW_PER_AGENT = 32  # new Pending rows per reporting PC and run
MAX_NEW_PER_RUN = 128  # new Pending rows per run in all
FIRST_SEEN_KEY = "discovery.first_seen"  # app_settings: MAC -> time of the first table that listed it (ISO)
FIRST_SEEN_KEEP = timedelta(days=2)
FIRST_SEEN_MAX = 4096
FIRST_SEEN_PER_AGENT = 256  # first sightings noted per reporting PC and run
FIRST_SEEN_PER_RUN = 1024
DELETE_RETIRED_AFTER = timedelta(days=30)
DELETE_PER_RUN = 400  # the rest goes in the next run
OWN_SOURCES = frozenset({"probe", "zabbix"})  # the VM's own probes (not a PC's report)
_DEFAULT_NOTE = re.compile(
    rf"(?:{re.escape(SCAN_NOTE)}|{re.escape(AGENT_NOTE)})(?:\. Maker \(from the MAC\): .{{1,80}})?"
)


# ---- Data ---------------------------------------------------------------------------------


@dataclass
class HostFind:
    ip: str
    ports: set[int] = field(default_factory=set)
    icmp: bool = False
    hostname: str | None = None
    name_source: str | None = None  # dns | netbios | zabbix
    sources: set[str] = field(default_factory=set)  # probe | zabbix | agents
    # From the agents' neighbour tables: the MAC, more IPs with the same MAC, the maker hint from the MAC.
    mac: str | None = None
    other_ips: list[str] = field(default_factory=list)
    vendor: str | None = None
    vendor_kind: str | None = None
    # When it was last confirmed on the network; None = now (a probe answer). Agents: the newest table in which the
    # neighbour was "reachable", or (confirmed=False) when a PC last listed it as stale / static.
    seen_at: datetime | None = None
    confirmed: bool = True
    neighbor_state: str | None = None  # the best state any PC reported: reachable | permanent | stale
    seen_by: list[str] = field(default_factory=list)  # host names of up to MAX_SEEN_BY PCs that reported it
    reporters: int = 0
    reporter_ids: list[int] = field(default_factory=list)  # the device ids of all PCs that reported it
    # The oldest and the newest of those PCs' tables that listed it (the flood guard's first / second sighting).
    first_listed_at: datetime | None = None
    last_listed_at: datetime | None = None

    @property
    def all_ips(self) -> list[str]:
        return [self.ip, *self.other_ips]

    def merge(self, other: HostFind) -> None:
        self.ports |= other.ports
        self.icmp = self.icmp or other.icmp
        self.sources |= other.sources
        if not self.hostname and other.hostname:
            self.hostname, self.name_source = other.hostname, other.name_source
        if other.confirmed and (not self.confirmed or _later(other.seen_at, self.seen_at)):
            self.seen_at = other.seen_at
        self.confirmed = self.confirmed or other.confirmed


def _later(a: datetime | None, b: datetime | None) -> bool:
    """a is later than b, where None means "now" (the latest possible)."""
    return a is None or (b is not None and a > b)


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
    sources: list[str] = field(default_factory=list)  # agents | probe | zabbix: what this run used
    targets: list[str] = field(default_factory=list)
    hosts_probed: int = 0
    agents: int = 0  # PCs whose neighbour table was read
    found: int = 0
    new: int = 0
    known: int = 0
    retired: int = 0
    waiting: int = 0  # new MACs seen once: listed when seen again (flood guard)
    deferred: int = 0  # new devices over this run's limits: listed in a later run
    deleted: int = 0  # untouched unknown devices retired automatically long ago, deleted
    unreliable: bool = False  # the active probe got implausible answers in at least one network
    unreliable_networks: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


# ---- Pure helpers ---------------------------------------------------------------------------


def guess_kind(ports: Iterable[int], vendor_kind: str | None = None) -> str:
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
    return vendor_kind if vendor_kind in KINDS else "unknown"


def parse_cidr_list(raw: str) -> list[str]:
    return [c.strip() for c in raw.replace(";", ",").split(",") if c.strip()]


def parse_sources(raw: str) -> tuple[set[str], list[str]]:
    """ORBIT_DISCOVERY_SOURCES -> (subset of {"agents", "active"}, words it doesn't know). Empty = "agents";
    "none" = no source."""
    out: set[str] = set()
    unknown: list[str] = []
    words = parse_cidr_list(raw.lower())
    for w in words:
        if w == "none":
            continue
        if w in _SOURCE_WORDS:
            out.add(_SOURCE_WORDS[w])
        else:
            unknown.append(w)
    if not words:
        out.add(SOURCE_AGENTS)
    return out, unknown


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


def network_of(ips: Iterable[str], used: list[str]) -> dict[str, str]:
    """IP -> the first network in `used` that holds it (the one expand_targets counted it for)."""
    nets = [(ipaddress.ip_network(n), n) for n in used]
    out: dict[str, str] = {}
    for ip in ips:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        for net, name in nets:
            if a in net:
                out[ip] = name
                break
    return out


def implausible_reason(probed: int, finds: list[HostFind], ports: Iterable[int]) -> str | None:
    """Why the answers from one probed network can't be real devices (None when they look plausible)."""
    answered = len(finds)
    if answered == 0:
        return None
    if probed >= UNRELIABLE_MIN_PROBED and answered > UNRELIABLE_MAX_RATE * probed:
        return f"{answered} of {probed} addresses answered"
    if answered >= UNRELIABLE_SAME_PORTS_MIN and answered >= probed and len({frozenset(f.ports) for f in finds}) == 1:
        return f"every probed address ({probed}) answered on the same ports"
    every = set(ports)
    if every and answered >= UNRELIABLE_ALL_PORTS_MIN and all(f.ports >= every for f in finds):
        return f"{answered} addresses answered on every probed port"
    return None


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


# ---- MAC addresses and a tiny maker table ----------------------------------------------------

_MAC_SEP = re.compile(r"[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(\1[0-9A-Fa-f]{2}){4}")
_MAC_BARE = re.compile(r"[0-9A-Fa-f]{12}")


def normalize_mac(value: Any) -> str | None:
    """ "aa-bb-cc-dd-ee-ff" / "AA:BB:CC:DD:EE:FF" / "aabbccddeeff" -> "AA:BB:CC:DD:EE:FF". None for anything else and
    for MACs no single device has (all zero, broadcast, multicast)."""
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not (_MAC_SEP.fullmatch(s) or _MAC_BARE.fullmatch(s)):
        return None
    hexs = re.sub(r"[:-]", "", s).upper()
    if hexs == "000000000000" or int(hexs[:2], 16) & 1:
        return None
    return ":".join(hexs[i : i + 2] for i in range(0, 12, 2))


# Common makers by the first three bytes of the MAC: a hint only, no download. The kind is used when the ports
# say nothing (the agents' tables have no ports). HP, Dell, TP-Link and the like make PCs or network cards too,
# so they give no kind.
_OUI_TABLE: tuple[tuple[str, str | None, str], ...] = (
    ("VirtualBox VM", None, "080027"),
    ("Hyper-V VM", None, "00155D"),
    ("VMware VM", None, "005056 000C29 000569 001C14"),
    ("QEMU / KVM VM", None, "525400"),
    ("Raspberry Pi", "linux", "B827EB DCA632 E45F01 28CDC1 D83ADD"),
    ("Fortinet", "network_device", "00090F 906CAC 704CA5 E81CBA 04D590 085B0E 94FF3C"),
    ("Sophos", "network_device", "001A8C 7C5A1C"),
    ("MikroTik", "network_device", "4C5E0C 6C3B6B 64D154 B869F4 CC2DE0 D4CA6D E48D8C 2CC81B 488F5A 744D28 DC2C6E"),
    (
        "Ubiquiti",
        "network_device",
        "24A43C 44D9E7 687251 788A20 802AA8 B4FBE4 DC9FDB F09FC2 FCECDA 18E829 7483C2 E063DA 0418D6 245A4C",
    ),
    ("TP-Link", None, "50C7BF 14CC20 F4F26D EC086B 98DAC4 B04E26 6032B1 30B5C2 C04A00 54C80F E848B8 18D6C7"),
    ("D-Link", None, "00055D 000D88 001195 001346 0015E9 00179A 00195B 001B11 001CF0 001E58 002191 0022B0 002401"),
    ("Hikvision", "camera", "4419B6 BCAD28 C056E3 4CBD8F 2857BE A41437 1868CB C42F90 54C415 8CE748 94E1AC E0BAAD"),
    ("Dahua", "camera", "3CEF8C 9002A9 4C11BF E0508B 14A78B 38AF29 9C1463 A0BD1D B44C3B BC325F E4246C"),
    ("Canon", "printer", "001E8F 180CAC 2C9EFC 888717 00BBC1 F48139 000085 60128B"),
    ("Epson", "printer", "0026AB 64EB8C 44D244 A4EE57 381A52 DCCD2F E0BB9E 9CAED3 B0E892"),
    ("Brother", "printer", "008077 001BA9 30055C 3C2AF4 B42200"),
    ("Ricoh", "printer", "002673 583879 000074"),
    ("Kyocera", "printer", "00C0EE 0017C8"),
    ("Xerox", "printer", "0000AA 9C934E 080037"),
    ("Konica Minolta", "printer", "00206B"),
    ("Lexmark", "printer", "000400 0021B7"),
    (
        "HP",
        None,
        "001B78 0017A4 001E0B 00215A 00237D 0025B3 002655 3CD92B 9C8E99 A0D3C1 10604B 2C44FD 705A0F 9457A5 ECB1D7 "
        "B05ADA 3863BB FC15B4 80CE62 3C5282 5CB901 98E7F4 A0481C 480FCF 645106 6CC217 68B599",
    ),
    (
        "Dell",
        None,
        "F8BC12 1866DA B083FE D4BED9 141877 F48E38 54BF64 989096 E454E8 B8CA3A 509A4C A4BB6D C81F66 74867A 001422 "
        "00219B 0026B9 847BEB 18DBF2",
    ),
    ("Intel", None, "001B21 001517 A0369F 6805CA 001E67"),
    ("Realtek", None, "00E04C"),
    ("Gigabyte", None, "10FFE0 1C1B0D E0D55E B42E99 18C04D 74563C 50E549 94DE80 408D5C D85ED3 00241D"),
    ("ASUS", None, "04D4C4 2C4D54 107B44 1C872C 305A3A 38D547 40167E 50465D AC220B"),
    ("Yealink (IP phone)", None, "805EC0 001565 249AD8 44DBD2"),
    ("Grandstream (IP phone)", None, "000B82 C074AD"),
    ("Polycom (IP phone)", None, "0004F2 64167F"),
)
OUI: dict[str, tuple[str, str | None]] = {
    oui: (vendor, kind) for vendor, kind, ouis in _OUI_TABLE for oui in ouis.split()
}
PRIVATE_MAC = "Private MAC (phone, laptop or virtual)"


def mac_vendor(mac: str | None) -> tuple[str | None, str | None]:
    """(maker hint, kind hint) for a normalized MAC. A locally administered MAC (phones and laptops pick a random one
    per Wi-Fi network; also VMs and containers) says so instead of a maker."""
    if not mac:
        return None, None
    oui = mac.replace(":", "")[:6]
    hit = OUI.get(oui)
    if hit is not None:
        return hit
    if int(oui[:2], 16) & 2:
        return PRIVATE_MAC, None
    return None, None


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


# ---- The agents' neighbour tables (orbit.neighbors) -------------------------------------------------


def _lan_ip(value: Any) -> str | None:
    """A private IPv4 host address a device on a LAN can have, else None."""
    try:
        a = ipaddress.IPv4Address(str(value).strip())
    except ValueError:
        return None
    if not a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_unspecified or a.is_reserved:
        return None
    return str(a)


def parse_neighbors(value: Any) -> list[tuple[str, str, str]] | None:
    """One orbit.neighbors value -> [(ip, MAC, state)] (valid, de-duplicated, at most MAX_NEIGHBORS_PER_AGENT).
    None when the value is not a neighbour table at all."""
    data = value
    if isinstance(value, str):
        try:
            data = json.loads(value)
        except ValueError:
            return None
    rows = data.get("neighbors") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    out: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for n in rows[:MAX_NEIGHBORS_PER_AGENT]:
        if not isinstance(n, dict):
            continue
        ip, mac = _lan_ip(n.get("ip")), normalize_mac(n.get("mac"))
        state = str(n.get("state") or "").strip().lower()
        if ip is None or mac is None or state not in NEIGHBOR_STATES or (ip, mac) in seen:
            continue
        seen.add((ip, mac))
        out.append((ip, mac, state))
    return out


@dataclass
class _Sighting:
    """One MAC across all agents' tables."""

    mac: str
    listed: dict[str, datetime] = field(default_factory=dict)  # ip -> newest table that listed it
    reachable: dict[str, datetime] = field(default_factory=dict)  # ip -> newest table where it was reachable
    states: set[str] = field(default_factory=set)
    reporters: dict[int, str] = field(default_factory=dict)  # agent device id -> host name
    tables: dict[int, datetime] = field(default_factory=dict)  # agent device id -> time of its table

    def add(self, ip: str, state: str, at: datetime, device: Device) -> None:
        if ip not in self.listed or self.listed[ip] < at:
            self.listed[ip] = at
        if state == "reachable" and (ip not in self.reachable or self.reachable[ip] < at):
            self.reachable[ip] = at
        self.states.add(state)
        self.reporters[device.id] = device.hostname
        self.tables[device.id] = at

    def to_find(self) -> HostFind:
        epoch = datetime.fromtimestamp(0, UTC)

        def order(ip: str) -> tuple[float, float, int]:
            return (
                -self.reachable.get(ip, epoch).timestamp(),
                -self.listed[ip].timestamp(),
                int(ipaddress.IPv4Address(ip)),
            )

        ips = sorted(self.listed, key=order)[:MAX_IPS_PER_MAC]
        confirmed = bool(self.reachable)
        vendor, vendor_kind = mac_vendor(self.mac)
        state = next(s for s in ("reachable", "permanent", "stale") if s in self.states)
        return HostFind(
            ip=ips[0],
            other_ips=ips[1:],
            sources={"agents"},
            mac=self.mac,
            vendor=vendor,
            vendor_kind=vendor_kind,
            seen_at=max(self.reachable.values()) if confirmed else max(self.listed.values()),
            confirmed=confirmed,
            neighbor_state=state,
            seen_by=sorted(self.reporters.values(), key=str.lower)[:MAX_SEEN_BY],
            reporters=len(self.reporters),
            reporter_ids=sorted(self.tables),
            first_listed_at=min(self.tables.values()),
            last_listed_at=max(self.tables.values()),
        )


def agent_finds(
    db: Session, client: Any, now: datetime, max_age: timedelta, stats: RunStats, max_finds: int = 4096
) -> list[HostFind]:
    """Merge the orbit.neighbors values of every APPROVED agent device into one find per MAC. Pending agents are
    not read: an unvetted PC could otherwise fill the Pending page with made-up neighbours."""
    agents = db.scalars(
        select(Device).where(
            Device.discovered_by == "agent", Device.state == "approved", Device.zabbix_host_id.is_not(None)
        )
    ).all()
    by_host = {str(d.zabbix_host_id): d for d in agents}
    if not by_host:
        return []
    items = client.item_get(
        hostids=sorted(by_host), filter={"key_": [KEY_NEIGHBORS]}, output=["itemid", "hostid", "lastvalue", "lastclock"]
    )
    oldest = now - max_age
    seen: dict[str, _Sighting] = {}
    for it in items:
        dev = by_host.get(str(it.get("hostid")))
        try:
            clock = int(it.get("lastclock") or 0)
        except (TypeError, ValueError):
            clock = 0
        if dev is None or clock <= 0:
            continue
        at = min(datetime.fromtimestamp(clock, UTC), now)
        if at < oldest:
            continue  # the PC has not reported for a long time: its table says nothing about today
        rows = parse_neighbors(it.get("lastvalue"))
        if rows is None:
            continue
        stats.agents += 1
        nat = vbox_nat_networks(dev.ips)
        for ip, mac, state in rows:
            if nat and any(ipaddress.ip_address(ip) in n for n in nat):
                continue  # a lab VM's VirtualBox NAT (10.0.2.2, 10.0.2.3): not a device on an office network
            seen.setdefault(mac, _Sighting(mac)).add(ip, state, at, dev)
    finds = [s.to_find() for s in seen.values()]
    if len(finds) > max_finds:
        stats.errors.append(f"Neighbour tables list {len(finds)} devices; only the {max_finds} seen last are used")
        finds.sort(key=lambda f: (f.confirmed, f.seen_at or now), reverse=True)
        finds = finds[:max_finds]
    return finds


def merge_finds(agent_list: list[HostFind], active: list[HostFind]) -> list[HostFind]:
    """One list for apply_finds: an agent find (one per MAC) takes the probe answers for its IPs; the other probe
    answers stay one per IP."""
    by_ip = {f.ip: f for f in active}
    out: list[HostFind] = []
    for f in agent_list:
        for ip in f.all_ips:
            other = by_ip.pop(ip, None)
            if other is not None:
                f.merge(other)
        out.append(f)
    out.extend(by_ip.values())
    return out


# ---- Applying results to the database ------------------------------------------------------------


def _device_ips(d: Device) -> set[str]:
    out = {d.primary_ip} if d.primary_ip else set()
    for i in d.ips or []:
        if isinstance(i, dict) and i.get("ip"):
            out.add(str(i["ip"]))
    return out


def _device_macs(d: Device) -> set[str]:
    out: set[str] = set()
    for i in d.ips or []:
        if isinstance(i, dict) and (m := normalize_mac(i.get("mac"))):
            out.add(m)
    if m := normalize_mac(_discovery_info(d).get("mac")):
        out.add(m)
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


def _older(current: datetime | None, seen: datetime) -> bool:
    return current is None or current < seen


def _known_indexes(devices: Iterable[Device]) -> tuple[dict[str, Device], dict[str, Device]]:
    """IP -> device and MAC -> device for every known device (anything but an open unknown)."""
    by_ip: dict[str, Device] = {}
    by_mac: dict[str, Device] = {}
    for d in devices:
        if _is_open_unknown(d):
            continue
        for ip in _device_ips(d):
            by_ip.setdefault(ip, d)
        for mac in _device_macs(d):
            by_mac.setdefault(mac, d)
    return by_ip, by_mac


def _scan_fields(d: Device, f: HostFind, now: datetime, seen: datetime, first_run: str | None = None) -> None:
    info = _discovery_info(d)
    probed = bool(f.sources & {"probe", "zabbix"})
    # The agents' tables carry no ports: a device found by the probe earlier keeps its ports and ping.
    ports = set(f.ports) if probed else {p for p in info.get("ports") or [] if isinstance(p, int)}
    mac = f.mac or normalize_mac(info.get("mac"))
    vendor, vendor_kind = mac_vendor(mac)
    info.update(
        {
            "kind": guess_kind(ports, vendor_kind),
            "ports": sorted(ports),
            "icmp": f.icmp if probed else bool(info.get("icmp")),
            "sources": sorted(f.sources),
            "name_source": f.name_source or info.get("name_source"),
            "last_found_at": iso(now),
        }
    )
    if mac:
        info["mac"] = mac
    if vendor:
        info["vendor"] = vendor
    else:
        info.pop("vendor", None)
    if "agents" in f.sources:
        info["neighbor_state"] = f.neighbor_state
        info["seen_by"] = list(f.seen_by)
        info["reporters"] = f.reporters
        if f.confirmed:
            info["last_confirmed_at"] = iso(seen)
    if first_run:
        info.setdefault("first_run_id", first_run)
    info.setdefault("first_found_at", iso(now))
    info.pop("auto_retired", None)
    _set_discovery_info(d, info)
    if probed:
        d.open_ports = [{"proto": "tcp", "port": p, "address": f.ip, "process": ""} for p in sorted(f.ports)]
    d.ips = [
        {"interface": "scan", "ip": ip, "prefix": 32, "mac": mac or "", "gateway": None, "dhcp": False}
        for ip in f.all_ips
    ]
    if f.hostname and d.hostname in ("", d.primary_ip, f.ip):
        d.hostname = f.hostname[:128]
    elif d.hostname == d.primary_ip and d.primary_ip != f.ip:
        d.hostname = f.ip  # a device without a name is shown by its address: follow a new one
    d.primary_ip = f.ip
    if f.confirmed and _older(d.last_seen_at, seen):
        d.last_seen_at = seen


@dataclass
class _Budget:
    """How many new devices one run may take: at most `per_agent` per reporting PC and `total` in all. A device
    several PCs reported uses the allowance of the first of them that has some left; a probe find only the total."""

    per_agent: int
    total: int
    used: Counter[int] = field(default_factory=Counter)
    taken: int = 0
    refused: int = 0

    def take(self, f: HostFind) -> bool:
        agent = next((a for a in f.reporter_ids if self.used[a] < self.per_agent), None)
        if self.taken >= self.total or (f.reporter_ids and agent is None):
            self.refused += 1
            return False
        if agent is not None:
            self.used[agent] += 1
        self.taken += 1
        return True


def load_first_seen(db: Session, now: datetime) -> dict[str, datetime]:
    """MAC -> the first table that listed it, for new MACs not listed yet (entries older than FIRST_SEEN_KEEP are
    dropped)."""
    row = db.get(AppSetting, FIRST_SEEN_KEY)
    value = row.value if row is not None else None
    oldest = now - FIRST_SEEN_KEEP
    out: dict[str, datetime] = {}
    for mac, at in value.items() if isinstance(value, dict) else ():
        m = normalize_mac(mac)
        t = parse_ts(at) if isinstance(at, str) else None
        if m is not None and t is not None and t >= oldest:
            out[m] = t
    return out


def save_first_seen(db: Session, first_seen: dict[str, datetime]) -> None:
    keep = sorted(first_seen.items(), key=lambda kv: kv[1], reverse=True)[:FIRST_SEEN_MAX]
    row = db.get(AppSetting, FIRST_SEEN_KEY)
    if row is None:
        if not keep:
            return
        row = AppSetting(key=FIRST_SEEN_KEY)
        db.add(row)
    row.value = {mac: iso(at) for mac, at in keep}
    row.updated_by = "orbit"
    row.updated_at = utcnow()


def _seen_twice(f: HostFind, first_seen: dict[str, datetime], budget: _Budget, now: datetime) -> bool:
    """A new MAC counts once two PCs list it, or once a PC's table newer than its first sighting lists it again. The
    first sighting is noted here (within the budget)."""
    first = first_seen.get(f.mac) if f.mac else None
    if f.mac and first is None and budget.take(f):
        first = first_seen[f.mac] = f.first_listed_at or now
    if f.reporters >= 2:
        return True
    return first is not None and f.last_listed_at is not None and f.last_listed_at > first


def apply_finds(db: Session, finds: Iterable[HostFind], now: datetime, stats: RunStats) -> None:
    devices = list(db.scalars(select(Device).where(Device.state != "retired")).all())
    known_ip, known_mac = _known_indexes(devices)
    # Firewalls are Orbit objects of their own (Firewalls page): their management address is not an unknown device.
    infra_ips = {str(ip).strip() for ip in db.scalars(select(Firewall.mgmt_ip)).all() if ip}
    scan_rows = list(db.scalars(select(Device).where(Device.discovered_by == "scan").order_by(Device.id)).all())
    by_key = {d.device_key: d for d in scan_rows}
    by_mac: dict[str, Device] = {}
    open_by_ip: dict[str, Device] = {}
    # IPs (and MACs) an admin chose to ignore on the Pending page (whatever their key): never listed again. Their
    # "last seen" still moves, for the Ignored devices list.
    ignored_ip: dict[str, Device] = {}
    ignored_mac: dict[str, Device] = {}
    for d in scan_rows:
        info = _discovery_info(d)
        mac = normalize_mac(info.get("mac"))
        if d.state == "retired" and info.get("ignored"):
            if d.primary_ip:
                ignored_ip.setdefault(d.primary_ip, d)
            if mac:
                ignored_mac.setdefault(mac, d)
            continue
        if mac and (mac not in by_mac or by_mac[mac].state == "retired"):
            by_mac[mac] = d
        if d.state == "pending" and d.primary_ip:
            open_by_ip.setdefault(d.primary_ip, d)

    # Flood guard: new MACs need a second sighting, and each run adds a limited number of new devices. Devices that
    # several PCs agree on, and confirmed (reachable) ones, go first when a limit is reached.
    first_seen = load_first_seen(db, now)
    first_budget = _Budget(FIRST_SEEN_PER_AGENT, FIRST_SEEN_PER_RUN)
    new_budget = _Budget(MAX_NEW_PER_AGENT, MAX_NEW_PER_RUN)
    # Request 147: when the network still shows an agent PC (any source, confirmed), for "PC Helper missing on a PC
    # that is on the network" (app/agent_uninstall.py). Only a hint for an alert; it never keeps a PC looking online.
    net_seen: dict[int, datetime] = {}
    for f in sorted(finds, key=lambda f: (-f.reporters, not f.confirmed)):
        stats.found += 1
        seen = f.seen_at or now
        ips = f.all_ips
        kd = (known_mac.get(f.mac) if f.mac else None) or next((known_ip[i] for i in ips if i in known_ip), None)
        if kd is not None or any(i in infra_ips for i in ips):
            stats.known += 1
            # One PC's neighbour table only moves "last seen" of a device discovery found itself: agent PCs and the
            # other known devices have their own data, and a forged table must not keep a dead PC looking alive.
            own_eyes = bool(f.sources & OWN_SOURCES)
            if (
                kd is not None
                and (kd.discovered_by == "scan" or own_eyes)
                and f.confirmed
                and _older(kd.last_seen_at, seen)
            ):
                kd.last_seen_at = seen
            if kd is not None and kd.discovered_by == "agent" and f.confirmed:
                net_seen[kd.id] = max(net_seen.get(kd.id, seen), seen)
            continue
        hidden = (ignored_mac.get(f.mac) if f.mac else None) or next(
            (ignored_ip[i] for i in ips if i in ignored_ip), None
        )
        if hidden is not None:
            if f.confirmed and _older(hidden.last_seen_at, seen):
                hidden.last_seen_at = seen
            continue
        d = _scan_row_for(f, by_key, by_mac, open_by_ip)
        if d is not None and d.state == "retired":
            if not _discovery_info(d).get("auto_retired"):
                continue  # removed by an admin: stays hidden
            if not f.confirmed:
                continue  # a stale or static neighbour entry doesn't bring a retired device back
            if not new_budget.take(f):
                stats.deferred += 1
                continue
            d.state = "pending"
            d.retired_at = None
            _scan_fields(d, f, now, seen)
            _new_device_event(db, d, f)
            access_history.record_auto(
                db, "rejoined", d, f"Found again on the network ({_found_how(f)})", source_ip=f.ip
            )
            stats.new += 1
            continue
        if d is None:
            if f.mac and not _seen_twice(f, first_seen, first_budget, now):
                if f.mac in first_seen:
                    stats.waiting += 1
                continue
            if not new_budget.take(f):
                stats.deferred += 1
                continue
            if f.mac:
                first_seen.pop(f.mac, None)
            key = f"SCAN-{f.mac}" if f.mac else f"SCAN-{f.ip}"
            note = AGENT_NOTE if "agents" in f.sources else SCAN_NOTE
            if f.vendor:
                note += f". Maker (from the MAC): {f.vendor}"
            d = Device(
                device_key=key,
                serial=key,
                hostname=(f.hostname or f.ip)[:128],
                type="unknown",
                state="pending",
                discovered_by="scan",
                primary_ip=f.ip,
                notes=note,
                created_at=now,
                last_seen_at=seen,
            )
            db.add(d)
            _scan_fields(d, f, now, seen, first_run=stats.id)
            db.flush()
            by_key[key] = d
            if f.mac:
                by_mac[f.mac] = d
            open_by_ip.setdefault(f.ip, d)
            _new_device_event(db, d, f)
            access_history.record_auto(db, "found", d, f"Found on the network ({_found_how(f)})", source_ip=f.ip)
            stats.new += 1
            continue
        _scan_fields(d, f, now, seen)
        if f.mac:
            by_mac.setdefault(f.mac, d)

    save_first_seen(db, first_seen)
    if net_seen:
        from .agent_uninstall import note_network_seen

        note_network_seen(db, net_seen, now)
    if stats.waiting:
        stats.errors.append(
            f"New devices seen once, listed when a PC reports them again or a second PC sees them: {stats.waiting}"
        )
    if first_budget.refused:
        stats.errors.append(
            f"New devices not noted this run (at most {FIRST_SEEN_PER_AGENT} per reporting PC and "
            f"{FIRST_SEEN_PER_RUN} per run), noted in a later run: {first_budget.refused}"
        )
    if stats.deferred:
        stats.errors.append(
            f"New devices over this run's limit (at most {MAX_NEW_PER_AGENT} per reporting PC and {MAX_NEW_PER_RUN} "
            f"per run), listed in a later run: {stats.deferred}"
        )


def _untouched(d: Device) -> bool:
    """An unknown device nobody worked on: still exactly as discovery made it (the purge command's rules)."""
    info = _discovery_info(d)
    if d.state != "retired" or not info.get("auto_retired") or info.get("ignored"):
        return False  # pending, or removed / ignored by an admin (that keeps its IP and MAC hidden)
    if d.approved_at is not None or d.type != "unknown":
        return False
    if d.notes and not _DEFAULT_NOTE.fullmatch(d.notes):
        return False
    return not any(
        (
            d.room_id,
            d.alias,
            d.assigned_user,
            d.department,
            d.asset_tag,
            d.consent_at,
            d.consent_by,
            d.serves_branch_id,
            d.serves_room_id,
            d.power_protect,
            d.category_id,
            d.rdp_address,
            d.zabbix_host_id,
            d.mesh_node_id,
            d.agent_version,
        )
    )


def delete_old_unknowns(
    db: Session, now: datetime, stats: RunStats, finds: Iterable[HostFind], after: timedelta = DELETE_RETIRED_AFTER
) -> None:
    """Delete unknown devices retired automatically more than `after` ago, with their new_device events, when nobody
    touched them (never approved, not ignored or removed by an admin, no details, no audit entry, nothing else
    pointing at them: app/discovery_cli.py's rules) and no PC lists them in this run (a device still listed as stale
    stays retired, so it doesn't come back as new)."""
    from .discovery_cli import PurgePlan, _find_references  # the CLI imports this module

    listed_macs = {f.mac for f in finds if f.mac}
    listed_ips = {ip for f in finds for ip in f.all_ips}
    cutoff = now - after
    rows = db.scalars(
        select(Device)
        .where(
            Device.discovered_by == "scan",
            Device.state == "retired",
            Device.approved_at.is_(None),
            Device.retired_at.is_not(None),
            Device.retired_at < cutoff,
        )
        .order_by(Device.id)
    ).all()
    old = [
        d
        for d in rows
        if _untouched(d)
        and normalize_mac(_discovery_info(d).get("mac")) not in listed_macs
        and d.primary_ip not in listed_ips
    ][:DELETE_PER_RUN]
    if not old:
        return
    audited = {
        int(x)
        for x in db.scalars(
            select(AuditLog.target_id).where(
                AuditLog.target_type == "device", AuditLog.target_id.in_([d.id for d in old])
            )
        ).all()
        if x is not None
    }
    plan = PurgePlan(run_id=stats.id, window_from=cutoff, window_to=cutoff, window_source="auto")
    plan.devices = [d for d in old if d.id not in audited]
    if not plan.devices:
        return
    _find_references(db, plan)
    ids = [d.id for d in plan.devices if d.id not in plan.blockers]
    events = [ev for ev, dev in plan.events if dev not in plan.blockers]
    if not ids:
        return
    if events:
        db.execute(delete(Event).where(Event.id.in_(events), Event.kind == "new_device"))
    deleted = list(
        db.execute(
            delete(Device)
            .where(
                Device.id.in_(ids),
                Device.discovered_by == "scan",
                Device.state == "retired",
                Device.approved_at.is_(None),
            )
            .returning(Device.id)
        ).scalars()
    )
    # The access history outlives the device: its rows stay, without the device id (like "Delete for good"). Only
    # the devices really deleted: one approved or brought back in the meantime keeps its rows linked.
    access_history.forget_devices(db, deleted)
    stats.deleted += len(deleted)
    if stats.deleted:
        stats.errors.append(
            f"Unknown devices retired automatically over {after.days} days ago and never touched, deleted: "
            f"{stats.deleted}"
        )


def _scan_row_for(
    f: HostFind, by_key: dict[str, Device], by_mac: dict[str, Device], open_by_ip: dict[str, Device]
) -> Device | None:
    """The existing scan row of a find: by MAC (agents), else by its address key. A row the probe made by address
    becomes the MAC's row once a PC reports that MAC for the address."""
    if f.mac:
        d = by_mac.get(f.mac) or by_key.get(f"SCAN-{f.mac}")
        if d is not None:
            return d
        old = by_key.get(f"SCAN-{f.ip}")
        if old is not None and normalize_mac(_discovery_info(old).get("mac")) in (None, f.mac):
            return old
        return None
    return by_key.get(f"SCAN-{f.ip}") or open_by_ip.get(f.ip)


def _found_how(f: HostFind) -> str:
    """How a find came in, for the access history note."""
    return "a PC's network neighbour table" if "agents" in f.sources else "network scan"


def _new_device_event(db: Session, d: Device, f: HostFind) -> None:
    label = f"{f.hostname} ({f.ip})" if f.hostname else f.ip
    if f.vendor:
        label += f" ({f.vendor})"
    db.add(
        Event(
            at=utcnow(),
            severity="info",
            kind="new_device",
            title=f"Unknown device found on the network: {label}"[:255],  # DNS names can be long
            device_id=d.id,
        )
    )


def retire_unknowns(db: Session, now: datetime, stats: RunStats, retire_after: timedelta = RETIRE_AFTER) -> None:
    """Retire pending unknown devices not seen for `retire_after`, and those whose IP or MAC now belongs to a known
    device (for example after the agent was installed)."""
    devices = list(db.scalars(select(Device).where(Device.state != "retired")).all())
    known_ip, known_mac = _known_indexes(devices)
    cutoff = now - retire_after
    for d in devices:
        if not _is_open_unknown(d):
            continue
        info = _discovery_info(d)
        mac = normalize_mac(info.get("mac"))
        seen = d.last_seen_at or d.created_at
        if d.primary_ip and d.primary_ip in known_ip:
            owner = known_ip[d.primary_ip]
            info["superseded_by"] = owner.id
            why = f"Its address now belongs to {owner.alias or owner.hostname}"
        elif mac and mac in known_mac:
            owner = known_mac[mac]
            info["superseded_by"] = owner.id
            why = f"Its network card now belongs to {owner.alias or owner.hostname}"
        elif seen is None or seen >= cutoff:
            continue
        else:
            why = f"Not seen on the network for {retire_after.days} days"
        info["auto_retired"] = True
        _set_discovery_info(d, info)
        d.state = "retired"
        d.retired_at = now
        access_history.record_auto(db, "retired", d, why)
        stats.retired += 1


# ---- Run history (app_settings "discovery.runs") --------------------------------------------------


def run_record(stats: RunStats) -> dict[str, Any]:
    return {
        "id": stats.id,
        "trigger": stats.trigger,
        "started_at": iso(stats.started_at),
        "finished_at": iso(stats.finished_at) if stats.finished_at else None,
        "duration_seconds": stats.duration_seconds,
        "sources": list(stats.sources),
        "targets": list(stats.targets),
        "hosts_probed": stats.hosts_probed,
        "agents": stats.agents,
        "found": stats.found,
        "new": stats.new,
        "known": stats.known,
        "retired": stats.retired,
        "waiting": stats.waiting,
        "deferred": stats.deferred,
        "deleted": stats.deleted,
        "unreliable": stats.unreliable,
        "unreliable_networks": list(stats.unreliable_networks),
        "errors": list(stats.errors[:50]),
    }


def run_from_record(rec: dict[str, Any]) -> RunStats | None:
    started = parse_ts(rec.get("started_at")) if isinstance(rec.get("started_at"), str) else None
    if not isinstance(rec.get("id"), str) or started is None:
        return None
    finished = parse_ts(rec.get("finished_at")) if isinstance(rec.get("finished_at"), str) else None

    def num(key: str) -> int:
        v = rec.get(key)
        return v if isinstance(v, int) and not isinstance(v, bool) else 0

    def strs(key: str) -> list[str]:
        v = rec.get(key)
        return [str(x) for x in v] if isinstance(v, list) else []

    dur = rec.get("duration_seconds")
    return RunStats(
        id=str(rec["id"]),
        trigger="manual" if rec.get("trigger") == "manual" else "schedule",
        started_at=started,
        finished_at=finished,
        duration_seconds=float(dur) if isinstance(dur, (int, float)) and not isinstance(dur, bool) else None,
        sources=[s for s in strs("sources") if s in ("agents", "probe", "zabbix")],
        targets=strs("targets"),
        hosts_probed=num("hosts_probed"),
        agents=num("agents"),
        found=num("found"),
        new=num("new"),
        known=num("known"),
        retired=num("retired"),
        waiting=num("waiting"),
        deferred=num("deferred"),
        deleted=num("deleted"),
        unreliable=rec.get("unreliable") is True,
        unreliable_networks=strs("unreliable_networks"),
        errors=strs("errors"),
    )


def load_runs(db: Session) -> list[dict[str, Any]]:
    row = db.get(AppSetting, RUN_HISTORY_KEY)
    value = row.value if row is not None else None
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def save_run(db: Session, stats: RunStats) -> None:
    runs = [r for r in load_runs(db) if r.get("id") != stats.id]
    runs.insert(0, run_record(stats))
    row = db.get(AppSetting, RUN_HISTORY_KEY)
    if row is None:
        row = AppSetting(key=RUN_HISTORY_KEY)
        db.add(row)
    row.value = runs[:RUN_HISTORY_KEEP]
    row.updated_by = "orbit"
    row.updated_at = utcnow()
    db.commit()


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
        self._sources, self._unknown_sources = parse_sources(settings.discovery_sources)
        self._lock = threading.Lock()
        self.current: RunStats | None = None
        self.last: RunStats | None = None
        self._history_loaded = False
        self.next_run_at: datetime | None = None

    @property
    def enabled(self) -> bool:
        return self.settings.discovery_enabled

    @property
    def agents_on(self) -> bool:
        return SOURCE_AGENTS in self._sources

    @property
    def active_on(self) -> bool:
        return SOURCE_ACTIVE in self._sources

    @property
    def max_age(self) -> timedelta:
        return timedelta(days=max(1, self.settings.discovery_max_age_days))

    @property
    def sources(self) -> list[str]:
        out: list[str] = []
        if self.agents_on and self.zabbix_client is not None:
            out.append("agents")
        if self.active_on:
            out.append("probe")
            if self.zabbix_client is not None:
                out.append("zabbix")
        return out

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
            self._history_loaded = True
            self.current = None
            self._lock.release()
        try:
            with self.factory() as db:
                save_run(db, stats)
        except Exception:  # the history is a convenience; the run itself is done
            log.exception("discovery run %s not saved in the run history", stats.id)
        log.info(
            "discovery %s: sources %s, %s probed, %s agents, %s found, %s new (%s waiting, %s over the limit), "
            "%s retired, %s deleted, %s notes%s",
            stats.id,
            ",".join(stats.sources) or "none",
            stats.hosts_probed,
            stats.agents,
            stats.found,
            stats.new,
            stats.waiting,
            stats.deferred,
            stats.retired,
            stats.deleted,
            len(stats.errors),
            f", UNRELIABLE: {', '.join(stats.unreliable_networks)}" if stats.unreliable else "",
        )
        return stats

    def run(self, trigger: str = "manual") -> RunStats | None:
        stats = self.try_start(trigger)
        return self.execute(stats) if stats else None

    def _run(self, stats: RunStats) -> None:
        stats.sources = self.sources
        for w in self._unknown_sources:
            stats.errors.append(f"ORBIT_DISCOVERY_SOURCES: '{w}' is not a source (use agents, active), ignored")
        with self.factory() as db:
            active = self._active_finds(db, stats) if self.active_on else []
            from_agents = self._agent_finds(db, stats) if self.agents_on else []
            if not self.agents_on and not self.active_on:
                stats.errors.append("No discovery source is on (ORBIT_DISCOVERY_SOURCES is empty or 'none')")
            now = utcnow()
            finds = merge_finds(from_agents, active)
            apply_finds(db, finds, now, stats)
            # A broken run must not retire everything; nor may one whose probe answers were thrown away. The clean-up
            # of long-retired rows also needs a good run: it keeps the ones a PC still lists.
            if stats.found > 0 and not stats.unreliable:
                retire_unknowns(db, now, stats, self.max_age)
                delete_old_unknowns(db, now, stats, finds)
            db.commit()

    def _agent_finds(self, db: Session, stats: RunStats) -> list[HostFind]:
        """The approved PCs' neighbour tables, read from Zabbix (one find per MAC)."""
        if self.zabbix_client is None:
            stats.errors.append(
                "Discovery from the agents' neighbour tables needs the Zabbix data source (ORBIT_DATA_SOURCE=zabbix)"
            )
            return []
        max_finds = max(1, self.settings.discovery_max_hosts)
        try:
            finds = agent_finds(db, self.zabbix_client, utcnow(), self.max_age, stats, max_finds)
        except Exception as exc:  # noqa: BLE001 - Zabbix down must not stop the other source
            log.warning("agent neighbour tables not read: %s", exc)
            stats.errors.append(
                f"Agent neighbour tables not read ({type(exc).__name__}); details are in the Orbit server log"
            )
            return []
        if stats.agents == 0:
            stats.errors.append(
                "No PC has sent a neighbour table yet (orbit.neighbors, agent 0.2.4, approved PCs only)"
            )
        return finds

    def _active_finds(self, db: Session, stats: RunStats) -> list[HostFind]:
        """Probe the target networks from the Orbit VM (+ Zabbix discovery rules). Networks whose answers are
        implausible (VirtualBox NAT answering for every address) give nothing."""
        opts = self.options()
        ips, used, errors = expand_targets(
            self.target_cidrs(db),
            max(1, self.settings.discovery_max_hosts),
            self.settings.discovery_allow_large,
            # Only an operator-set ORBIT_DISCOVERY_SUBNETS may include public ranges; networks added in
            # the UI can't point the scanner at the internet.
            private_only=not parse_cidr_list(self.settings.discovery_subnets),
        )
        stats.targets = used
        stats.errors.extend(errors)
        probe_finds: list[HostFind] = []
        if ips:
            stats.hosts_probed = len(ips)
            try:
                result = self.prober(ips, opts)
                stats.errors.extend(result.notes)
                probe_finds = list(result.finds)
            except Exception as exc:
                log.exception("discovery probe failed")
                stats.errors.append(f"Probe failed ({type(exc).__name__}); details are in the Orbit server log")
        elif not used:
            stats.errors.append(
                "No networks to scan. Add networks on the Networks page or set ORBIT_DISCOVERY_SUBNETS."
            )

        net_of = network_of(ips, used)
        probed = Counter(net_of.values())
        answers: dict[str, list[HostFind]] = {}
        for f in probe_finds:
            if f.ip in net_of:
                answers.setdefault(net_of[f.ip], []).append(f)
        bad = {n: r for n, fs in answers.items() if (r := implausible_reason(probed[n], fs, opts.ports))}
        if bad:
            stats.unreliable = True
            stats.unreliable_networks = [n for n in used if n in bad]
            notes = [
                f"{n}: scan not reliable ({bad[n]}). {NAT_REASON} Nothing was added from this network."
                for n in stats.unreliable_networks
            ]
            stats.errors[:0] = notes  # first, so the dashboard's scan notes start with it
        bad_nets = [ipaddress.ip_network(n) for n in bad]

        def in_bad(ip: str) -> bool:
            try:
                a = ipaddress.ip_address(ip)
            except ValueError:
                return False
            return any(a in n for n in bad_nets)

        finds: dict[str, HostFind] = {}
        for f in probe_finds:
            if not (bad_nets and in_bad(f.ip)):
                finds.setdefault(f.ip, HostFind(ip=f.ip)).merge(f)
        if self.zabbix_client is not None:
            try:
                for f in _zabbix_finds(self.zabbix_client):
                    # Zabbix network discovery also probes from inside the VM: the same NAT answers fool it.
                    if not (bad_nets and in_bad(f.ip)):
                        finds.setdefault(f.ip, HostFind(ip=f.ip)).merge(f)
            except Exception as exc:  # noqa: BLE001 - Zabbix down must not stop the probe results
                log.warning("zabbix discovery not read: %s", exc)
                stats.errors.append(f"Zabbix discovery not read: {exc}")
        return list(finds.values())

    def _stored_last(self) -> RunStats | None:
        """The newest run from the saved history (read once after a restart)."""
        if self._history_loaded:
            return None
        self._history_loaded = True
        try:
            with self.factory() as db:
                runs = load_runs(db)
        except Exception:  # noqa: BLE001 - e.g. the table doesn't exist yet
            return None
        return run_from_record(runs[0]) if runs else None

    def status(self) -> dict[str, Any]:
        cur = self.current
        if self.last is None:
            self.last = self._stored_last()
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
