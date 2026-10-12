"""Firewall stats from Zabbix: per-brand item-key mapping, WAN interface -> line mapping and health rules.

Templates (see infra/zabbix/README.md):
- FortiGate: Zabbix 7.0's official "FortiGate by SNMP"
  (https://git.zabbix.com/projects/ZBX/repos/zabbix/browse/templates/net/fortinet/fortigate_snmp?at=release/7.0)
- Sophos SFOS: Orbit's "Orbit Sophos SFOS by SNMP" (infra/zabbix/orbit-sophos-sfos-snmp.yaml), because
  Zabbix 7.0 ships no Sophos template. It uses the same key style, so most keys below are shared.

Both templates discover interfaces from IF-MIB with the item tag `interface: <ifName>`:
net.if.in[ifHCInOctets.<ifIndex>] / net.if.out[ifHCOutOctets.<ifIndex>] (bps) and
net.if.status[ifOperStatus.<ifIndex>] (1 up, 2 down, ...). A line's `firewall_port` is matched to that
ifName (case-insensitive; the interface alias is tried second).

Health rules (the thresholds are the constants below):
- unknown   the firewall has no Zabbix host, or SNMP availability is still unknown
- critical  SNMP unavailable (Zabbix marks the SNMP interface unavailable), or CPU or memory above 90 %
            in every sample of the last 5 minutes (at least 3 samples), or an active Zabbix problem of
            severity High/Disaster on the host
- warning   CPU or memory above 75 % now, or a WAN link (an interface mapped to a line) is down,
            or an enabled VPN tunnel is down
- ok        otherwise
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

from ..models import Firewall, Line
from .base import FirewallLive, LineLive, WanLive

CRIT_PCT = 90.0
WARN_PCT = 75.0
SUSTAIN_SECONDS = 300
SUSTAIN_MIN_SAMPLES = 3
PROBLEM_CRITICAL_SEVERITY = 4  # High
THREATS_WINDOW_SECONDS = 24 * 3600

IF_OPER_UP = 1
IF_OPER_DOWN = 2

# Contract field -> exact item key, per brand.
FIREWALL_KEYS: dict[str, dict[str, str | None]] = {
    "fortigate": {
        "cpu_pct": "system.cpu.util[fgSysCpuUsage.0]",  # FORTINET-FORTIGATE-MIB fgSysCpuUsage, %
        "mem_pct": "vm.memory.util[memoryUsedPercentage.0]",  # fgSysMemUsage, %
        "sessions": "net.ipv4.sessions[fgSysSesCount.0]",  # active sessions
        "uptime_seconds": "system.uptime[fgSysUpTime.0]",  # s (template multiplies ticks by 0.01)
        "firmware": "system.hw.firmware",  # fgSysVersion, e.g. "v7.2.8,build1639,240313 (GA.F)"
        "model": "system.hw.model",  # ENTITY-MIB entPhysicalModelName.1
        "serial": "system.hw.serialnumber",  # entPhysicalSerialNum.1 = syslog devid
        "sysname": "system.name",  # sysName = hostname = syslog devname
        "snmp_available": "zabbix[host,snmp,available]",  # 0 not available, 1 available, 2 unknown
        "threat_rate": "ips.blocked[fgIpsIntrusionsBlocked.0]",  # blocked intrusions per second
    },
    "sophos": {
        "cpu_pct": "system.cpu.util[hrProcessorLoad]",  # HOST-RESOURCES-MIB hrProcessorLoad, average of cores
        "mem_pct": "vm.memory.util[sfosMemoryPercentUsage.0]",  # SFOS-FIREWALL-MIB, %
        "sessions": None,  # SFOS-FIREWALL-MIB has no connection-count OID
        "uptime_seconds": "system.uptime[sfosUpTime.0]",
        "firmware": "system.hw.firmware",  # sfosDeviceFWVersion
        "model": "system.hw.model",  # sfosDeviceType
        "serial": "system.hw.serialnumber",  # sfosDeviceAppKey
        "sysname": "system.name",
        "snmp_available": "zabbix[host,snmp,available]",
        "threat_rate": None,  # no SNMP counter: threats come from syslog only
    },
}
VPN_STATUS_PREFIX = "vpn.tunnel.status["
VPN_ACTIVATED_PREFIX = "vpn.tunnel.activated["  # Sophos only (sfosIPSecVpnActivated: 0 off, 1 on)
# fgVpnTunEntStatus: 1 down, 2 up.  sfosIPSecVpnConnStatus: 0 inactive, 1 active, 2 partially active.
VPN_UP_VALUES = {"fortigate": {"2"}, "sophos": {"1", "2"}}

IF_KEY_RE = re.compile(r"^net\.if\.(in|out|status)\[if(?:HCInOctets|HCOutOctets|OperStatus)\.(\d+)\]$")
IF_NAME_RE = re.compile(r"^Interface (.+?)\((.*)\): ")
VPN_NAME_RE = re.compile(r"^VPN (.+?): Tunnel [Ss]tatus$")
BRACKET_INDEX_RE = re.compile(r"\.(\d+)\]$")


def _f(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _tag(item: dict[str, Any], name: str) -> str | None:
    for t in item.get("tags") or []:
        if isinstance(t, dict) and t.get("tag") == name and t.get("value"):
            return str(t["value"])
    return None


@dataclass
class IfaceStats:
    name: str
    alias: str = ""
    rx_bps: float | None = None
    tx_bps: float | None = None
    oper: int | None = None
    rx_itemid: str | None = None
    tx_itemid: str | None = None


@dataclass
class FirewallItems:
    """One firewall host's items, indexed for the mapping."""

    by_key: dict[str, dict[str, Any]] = field(default_factory=dict)
    ifaces: dict[str, IfaceStats] = field(default_factory=dict)  # lower-case ifName -> stats

    def value(self, key: str | None) -> Any:
        if not key:
            return None
        it = self.by_key.get(key)
        return it.get("lastvalue") if it else None

    def iface(self, port: str | None) -> IfaceStats | None:
        if not port:
            return None
        want = port.strip().lower()
        hit = self.ifaces.get(want)
        if hit is None:
            hit = next((i for i in self.ifaces.values() if i.alias and i.alias.strip().lower() == want), None)
        return hit


def index_firewall_items(items: list[dict[str, Any]]) -> FirewallItems:
    """Items of ONE host (item.get with name + tags)."""
    fi = FirewallItems()
    by_index: dict[str, IfaceStats] = {}
    for it in items:
        key = str(it.get("key_") or "")
        fi.by_key[key] = it
        m = IF_KEY_RE.match(key)
        if not m:
            continue
        kind, idx = m.groups()
        name = _tag(it, "interface")
        alias = _tag(it, "description") or ""
        nm = IF_NAME_RE.match(str(it.get("name") or ""))
        if name is None and nm:
            name = nm.group(1)
        if not alias and nm:
            alias = nm.group(2)
        st = by_index.setdefault(idx, IfaceStats(name=name or f"ifIndex {idx}", alias=alias))
        if name and st.name.startswith("ifIndex "):
            st.name = name
        if alias and not st.alias:
            st.alias = alias
        v = _f(it.get("lastvalue"))
        if kind == "in":
            st.rx_bps, st.rx_itemid = v, str(it.get("itemid") or "") or None
        elif kind == "out":
            st.tx_bps, st.tx_itemid = v, str(it.get("itemid") or "") or None
        else:
            st.oper = int(v) if v is not None else None
    for st in by_index.values():
        fi.ifaces.setdefault(st.name.lower(), st)
    return fi


def keys_for(brand: str) -> dict[str, str | None]:
    return FIREWALL_KEYS.get(brand, FIREWALL_KEYS["fortigate"])


def snmp_state(host: dict[str, Any] | None, fi: FirewallItems, brand: str) -> str:
    """online | offline | unknown, from the host's SNMP interface, else the availability item."""
    if host:
        snmp = [i for i in host.get("interfaces") or [] if str(i.get("type")) == "2"]
        if snmp:
            available = str(snmp[0].get("available"))
            if available == "1":
                return "online"
            if available == "2":
                return "offline"
    v = fi.value(keys_for(brand)["snmp_available"])
    if v is not None and str(v) in ("0", "1"):
        return "online" if str(v) == "1" else "offline"
    return "unknown"


def vpn_tunnels(fi: FirewallItems, brand: str) -> list[dict[str, Any]]:
    activated: dict[str, str] = {}
    for key, it in fi.by_key.items():
        if key.startswith(VPN_ACTIVATED_PREFIX) and (m := BRACKET_INDEX_RE.search(key)):
            activated[m.group(1)] = str(it.get("lastvalue"))
    up_values = VPN_UP_VALUES.get(brand, {"2"})
    out = []
    for key, it in fi.by_key.items():
        if not key.startswith(VPN_STATUS_PREFIX):
            continue
        m = BRACKET_INDEX_RE.search(key)
        if m and activated.get(m.group(1)) == "0":
            continue  # tunnel switched off on purpose
        name = _tag(it, "tunnel")
        if not name and (nm := VPN_NAME_RE.match(str(it.get("name") or ""))):
            name = nm.group(1)
        name = name or key[len(VPN_STATUS_PREFIX) : -1]
        out.append({"name": name, "up": str(it.get("lastvalue")) in up_values})
    return sorted(out, key=lambda t: t["name"].lower())


def wan_for_line(n: int, line: Line, lv: LineLive, fi: FirewallItems) -> WanLive:
    iface = fi.iface(line.firewall_port)
    name = line.firewall_port or f"wan{n}"
    if iface is None:
        return WanLive(name, line.id, lv.state, lv.rx_bps, lv.tx_bps)
    if iface.oper == IF_OPER_DOWN:
        state = "down"
    elif lv.state != "unknown":
        state = lv.state
    elif iface.oper == IF_OPER_UP:
        state = "up"
    else:
        state = "unknown"
    return WanLive(name, line.id, state, iface.rx_bps, iface.tx_bps)


def apply_iface_to_line(lv: LineLive, iface: IfaceStats | None) -> LineLive:
    """rx/tx of a line from its firewall interface; the link state fills in when no ping data exists."""
    if iface is None:
        return lv
    if iface.rx_bps is not None:
        lv.rx_bps = iface.rx_bps
    if iface.tx_bps is not None:
        lv.tx_bps = iface.tx_bps
    if lv.state == "unknown" and iface.oper in (IF_OPER_UP, IF_OPER_DOWN):
        lv.state = "up" if iface.oper == IF_OPER_UP else "down"
    elif iface.oper == IF_OPER_DOWN and lv.state == "up":
        lv.state = "degraded"
    return lv


def sustained_above(rows: list[dict[str, Any]], threshold: float) -> bool:
    vals = [v for r in rows if (v := _f(r.get("value"))) is not None]
    return len(vals) >= SUSTAIN_MIN_SAMPLES and min(vals) > threshold


def integrate_rate(rows: list[dict[str, Any]]) -> int | None:
    """Count from a per-second rate history (trapezoids between samples)."""
    pts = sorted(((int(r["clock"]), v) for r in rows if (v := _f(r.get("value"))) is not None), key=lambda p: p[0])
    if len(pts) < 2:
        return None
    total = sum((t2 - t1) * (v1 + v2) / 2 for (t1, v1), (t2, v2) in pairwise(pts))
    return round(total)


def firewall_health(
    fl: FirewallLive, problems: list[dict[str, Any]], cpu_rows: list[dict[str, Any]], mem_rows: list[dict[str, Any]]
) -> str:
    if fl.online == "offline":
        return "critical"
    if fl.online != "online":
        return "unknown"
    if sustained_above(cpu_rows, CRIT_PCT) or sustained_above(mem_rows, CRIT_PCT):
        return "critical"
    if any(int(p.get("severity", 0)) >= PROBLEM_CRITICAL_SEVERITY for p in problems):
        return "critical"
    if (fl.cpu_pct or 0) > WARN_PCT or (fl.mem_pct or 0) > WARN_PCT:
        return "warning"
    if any(w.state == "down" for w in fl.wan) or any(not t["up"] for t in fl.vpn_tunnels):
        return "warning"
    return "ok"


def map_firewall(
    fw: Firewall,
    fi: FirewallItems,
    host: dict[str, Any] | None,
    problems: list[dict[str, Any]],
    wans: list[WanLive],
    cpu_rows: list[dict[str, Any]] | None = None,
    mem_rows: list[dict[str, Any]] | None = None,
) -> FirewallLive:
    keys = keys_for(fw.brand)
    fl = FirewallLive(wan=wans)
    fl.online = snmp_state(host, fi, fw.brand)
    fl.snmp_connected = fl.online == "online"
    cpu = _f(fi.value(keys["cpu_pct"]))
    mem = _f(fi.value(keys["mem_pct"]))
    fl.cpu_pct = round(cpu, 1) if cpu is not None else None
    fl.mem_pct = round(mem, 1) if mem is not None else None
    sessions = _f(fi.value(keys["sessions"]))
    fl.sessions = int(sessions) if sessions is not None else None
    up = _f(fi.value(keys["uptime_seconds"]))
    fl.uptime_seconds = int(up) if up is not None else None
    firmware = str(fi.value(keys["firmware"]) or "").strip()
    fl.firmware = firmware or fw.firmware
    fl.vpn_tunnels = vpn_tunnels(fi, fw.brand)
    if fl.online != "online":  # stale last values are not shown as current
        fl.cpu_pct = fl.mem_pct = None
        fl.sessions = None
    fl.health = firewall_health(fl, problems, cpu_rows or [], mem_rows or [])
    return fl


def syslog_ids(fw: Firewall, fi: FirewallItems) -> list[str]:
    """Names a firewall's syslog lines can carry: the Orbit name, SNMP sysName and SNMP serial."""
    keys = keys_for(fw.brand)
    return [str(x) for x in (fw.name, fi.value(keys["sysname"]), fi.value(keys["serial"])) if x and str(x).strip()]


# ---- why SNMP isn't answering (from the Zabbix host interface's `error`) --------------------------------
# Zabbix 7.0 puts net-snmp's reason in the SNMP interface's `error`, e.g.
#   Timeout while connecting to "192.168.22.200:161".
#   Cannot connect to "192.168.22.200:161": Unknown user name.
#   Cannot connect to "...": Authentication failure (incorrect password, community or key).
#   Cannot connect to "...": Decryption error.    /  Unsupported security level.  /  Not in time window.
# A firewall that drops the query (SNMP not allowed for Orbit's address, or no route) gives the timeout.

NO_HOST = (
    "No Zabbix host for this firewall yet. Click Test connection: Orbit adds it to Zabbix with the saved "
    "SNMPv3 settings."
)

_SNMP_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("unknown_user", ("unknown user", "unknownusername")),
    ("auth", ("authentication failure", "wrong digest", "wrongdigest", "incorrect password")),
    ("priv", ("decryption", "decrypt")),
    ("level", ("unsupported security level", "unsupportedseclevel")),
    ("engine", ("not in time window", "unknown engine", "notintimewindow", "unknownengineid")),
    ("no_access", ("authorizationerror", "authorization error", "noaccess")),
    ("no_route", ("no route", "unreachable")),
    ("timeout", ("timeout", "timed out")),
]


def snmp_error_kind(error: str) -> str:
    """unknown_user | auth | priv | level | engine | no_access | no_route | timeout | other."""
    text = error.lower()
    for kind, needles in _SNMP_RULES:
        if any(n in text for n in needles):
            return kind
    return "other"


def explain_snmp_error(error: str, ip: str, port: str | int, source: str, user: str | None = None) -> str:
    """One plain-English line per SNMP failure, with what to ask the firewall team for."""
    kind = snmp_error_kind(error)
    who = f' "{user}"' if user else ""
    if kind == "timeout":
        return (
            f"No SNMP answer from {ip}:{port} (timeout). Ask the firewall team to allow SNMP from {source}: SNMP "
            f"access on the interface that has {ip}, {source} allowed for the SNMPv3 user (trusted host or local-in "
            f"policy), and UDP {port} open from {source} to {ip} on any firewall in between."
        )
    if kind == "no_route":
        return (
            f"No network route from Orbit to {ip} for SNMP. Ask the network team for a route and an allow rule from "
            f"{source} to {ip}, UDP {port}."
        )
    if kind == "unknown_user":
        return (
            f"The firewall answers SNMP but does not know the SNMPv3 user{who}. Ask the firewall team for the exact "
            "SNMPv3 username (capital letters matter) and save it in Edit."
        )
    if kind == "auth":
        return (
            "The firewall rejected the SNMPv3 auth password or auth protocol (wrong digest). Ask the firewall team "
            "which auth protocol the user has (e.g. SHA-256), pick the same in Edit and enter the auth password again."
        )
    if kind == "priv":
        return (
            "The firewall could not decrypt Orbit's SNMP request: the privacy protocol or privacy password is "
            'different. On a FortiGate or Sophos "AES" is AES-128 and "AES256" is AES-256: pick the same in Edit '
            "and enter the privacy password again."
        )
    if kind == "level":
        return (
            "The firewall's SNMPv3 user uses a different security level than Orbit's settings. Ask the firewall team "
            "for the user's level (authPriv = auth password + privacy password) and fill in the same in Edit."
        )
    if kind == "engine":
        return (
            "SNMPv3 engine ID or clock mismatch with the firewall; it usually clears by itself within a few minutes. "
            "If it stays, ask the firewall team to check the firewall's clock and restart its SNMP agent."
        )
    if kind == "no_access":
        return (
            f"The firewall accepts the SNMPv3 user{who} but gives it no read access. Ask the firewall team to enable "
            "queries for this user."
        )
    return f"SNMP to {ip}:{port} failed. Zabbix reports: {error.strip()[:200]}"


def snmp_interface(host: dict[str, Any] | None) -> dict[str, Any] | None:
    for i in (host or {}).get("interfaces") or []:
        if str(i.get("type")) == "2":
            return i  # type: ignore[no-any-return]
    return None


def snmp_problem(
    fw: Firewall, host: dict[str, Any] | None, source: str, *, snmp_saved: bool, user: str | None = None
) -> str | None:
    """Why SNMP isn't working right now, in one line; None when it works or isn't set up at all."""
    if host is None:
        return NO_HOST if snmp_saved else None
    name = str(host.get("name") or host.get("host") or "")
    if str(host.get("status")) == "1":
        return f'The firewall\'s Zabbix host "{name}" is disabled. Enable it in Zabbix (Data collection > Hosts).'
    iface = snmp_interface(host)
    if iface is None:
        return (
            f'The firewall\'s Zabbix host "{name}" has no SNMP interface. Add one on {fw.mgmt_ip}, port 161, or '
            "delete the host so Orbit creates its own."
        )
    available = str(iface.get("available"))
    if available == "1":
        return None
    ip, port = str(iface.get("ip") or fw.mgmt_ip), str(iface.get("port") or "161")
    error = str(iface.get("error") or "").strip()
    if error:
        return explain_snmp_error(error, ip, port, source, user)
    if available == "2":
        return f"Zabbix marks SNMP on {ip}:{port} as not available (no reason given yet). Click Test again in a minute."
    return f"Waiting for Zabbix's first SNMP poll of {ip}:{port} (up to a minute). Click Test again then."
