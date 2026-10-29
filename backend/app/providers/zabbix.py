"""Zabbix 7.0 provider: JSON-RPC client, item-key mapping and host sync into Orbit devices."""

from __future__ import annotations

import ipaddress
import itertools
import json
import logging
import re
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session

from .. import device_identity as identity
from .. import exchange_lines as exl
from .. import hw_change, orbit_av, orbit_doctor, pc_inventory, wake
from .. import linux as linux_os
from .. import market_hours as mhours
from ..agent_networks import ensure_agent_networks
from ..exchange_lines import ProbeResult
from ..firewalls import ApiCredentials, probe_api
from ..firewalls import snmp as fwsnmp
from ..firewalls.syslog import SyslogThreatCounter
from ..models import Device, Event, Firewall, Line, LogonEvent, RdpSession
from ..risk import ACTIVATION_STATUSES
from ..timeutil import parse_ts, utcnow
from ..type_guess import TypeGuess, guess_device_type
from . import zabbix_firewall as fwmap
from .base import (
    RANGE_SECONDS,
    DeviceLive,
    FirewallLive,
    FirewallTest,
    LineLive,
    LiveApp,
    LiveLogon,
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

log = logging.getLogger("orbit.zabbix")

# ---- Item keys --------------------------------------------------------------------

KEY_PING = "agent.ping"
KEY_UPTIME = "system.uptime"
KEY_CPU = "system.cpu.util"
KEY_RAM = "vm.memory.util"  # Linux agents
KEY_RAM_WIN = "vm.memory.size[pused]"  # Windows agents have no vm.memory.util
KEY_NET_IN = "net.if.in["
KEY_NET_OUT = "net.if.out["
KEY_INVENTORY = "orbit.inventory"
KEY_IPS = "orbit.ips"
KEY_SOFTWARE = "orbit.software"
KEY_PORTS = "orbit.ports"
KEY_INTERNET = "orbit.internet"
KEY_IDLE = "orbit.idle"
KEY_SESSIONS = "orbit.sessions"
# Every Windows machine: logged-in users with per-user CPU/RAM/I/O/GPU/connections (template "Orbit Windows").
KEY_USERS = "orbit.users"
KEY_USERS_COUNT = "orbit.users.count"
KEY_SECURITY = "orbit.security"
KEY_ANTIVIRUS = "orbit.antivirus"  # T11: antivirus versus PC Helper (app/orbit_av.py), kept in security["orbit_av"]
KEY_DOCTOR = "orbit.doctor"  # PC Helper 0.7.3: Orbit Doctor's report (app/orbit_doctor.py), kept in hardware["doctor"]
KEY_LOGONS = "orbit.logons"
# orbit.activity and orbit.events (agent 0.2.4) are read by app/pc_data.py.
# Outside view of the static IPs from the branch-PC outside checker (template "Orbit Outside Checker").
KEY_OUTSIDE = "orbit.outside"
# Wake readiness (every 15 min, Windows, small): kept with the hardware by the host sync (map_inventory, app/wake.py).
KEY_POWER = "orbit.power"
OUTSIDE_STALE_SECONDS = 600
VALUE_TYPE_TEXT = 4
LOGON_FIRST_LOOKBACK = 24 * 3600  # first pull after a backend start (Zabbix keeps 7 days)
LOGON_PULL_SECONDS = 120
LOGON_EVENT_KINDS = {"logon", "logoff", "failed", "lock", "unlock"}
# Simple checks on a line host (inside view) and on the probe host (outside view, per static IP).
KEY_ICMP = "icmpping"
KEY_ICMP_SEC = "icmppingsec"
KEY_ICMP_LOSS = "icmppingloss"
# Managed switches: template "Orbit Switch SNMP" (infra/zabbix/orbit-switch-snmp.yaml) on top of
# "Network Generic Device by SNMP" (or a vendor template), whose interface discovery gives
# net.if.in[ifHCInOctets.<ifIndex>], net.if.in.errors[ifInErrors.<ifIndex>], net.if.status[...], ...
KEY_SW_PORTS = "orbit.switch.ports"
KEY_SW_FDB = "orbit.switch.fdb"
KEY_SW_LLDP = "orbit.switch.lldp"
KEY_SW_MODEL = "orbit.switch.model"
SWITCH_STALE_SECONDS = 1800
# IF-MIB ifType values of physical ports: ethernetCsmacd, iso88023Csmacd, fastEther, gigabitEthernet.
PHYSICAL_IF_TYPES = {6, 7, 62, 69, 117}
# "... Software Version 7.0.3, build 123" / "FortiOS v7.2.5" / "Firmware: 2.1.0.8": first version-looking token.
SW_FIRMWARE_RE = re.compile(
    r"(?:(?:version|ver\.?|firmware|software|fortios|\bos)[\s:=]*v?|\bv)(\d+(?:\.\d+){1,3}\w*)", re.I
)
IF_ITEM_RE = re.compile(r'^net\.if\.(in|out|status|speed)(\.errors)?\["?[A-Za-z0-9]+\.(\d+)"?\]$')
SWITCH_TEMPLATES_DEFAULT = ["Network Generic Device by SNMP", "Orbit Switch SNMP"]
# Zabbix 7.0 interface codes (authprotocol / privprotocol), shared with the firewalls (app/firewalls/snmp.py).
SNMP_AUTH_PROTOCOLS = fwsnmp.AUTH_CODES
SNMP_PRIV_PROTOCOLS = fwsnmp.PRIV_CODES
# Firewalls: one Zabbix host per firewall that has SNMP settings in Orbit ("orbit-fw-<id>", tag orbit=firewall).
FIREWALL_GROUP_DEFAULT = "Orbit/Firewalls"
FIREWALL_TEMPLATES = {"fortigate": "FortiGate by SNMP", "sophos": "Orbit Sophos SFOS by SNMP"}
FIREWALL_TEMPLATE_HINT = {
    "fortigate": "It ships with Zabbix 7.0; import templates/net/fortinet/fortigate_snmp from Zabbix's release/7.0.",
    "sophos": "Import infra/zabbix/orbit-sophos-sfos-snmp.yaml first.",
}

# The items of the regular (30-second) refresh. The orbit.* keys are listed one by one, not as "orbit.": the agents'
# neighbour tables, work hours / app usage and PC events (SEPARATELY_READ_KEYS) are read by their own loops
# (app/discovery.py, app/pc_data.py), and their large values would otherwise ride along on every refresh.
ORBIT_ITEM_PREFIXES = [
    KEY_INVENTORY,
    KEY_IPS,
    KEY_SOFTWARE,
    KEY_PORTS,
    KEY_INTERNET,
    KEY_IDLE,
    KEY_SESSIONS,  # also orbit.sessions.count
    KEY_USERS,  # also orbit.users.count
    KEY_SECURITY,
    KEY_ANTIVIRUS,
    KEY_DOCTOR,
    KEY_LOGONS,
    KEY_OUTSIDE,
    KEY_POWER,
    "orbit.linecheck.",  # KEY_LINECHECK_PREFIX (defined further down)
    "orbit.switch.",
]
# orbit.policy (agent 0.3.0, restriction states) is read by app/restrictions.py's loop; orbit.clipboard (the copy-paste
# report) by app/clipboard.py's.
SEPARATELY_READ_KEYS = (
    "orbit.neighbors",
    "orbit.activity",
    "orbit.events",
    "orbit.policy",
    "orbit.usb",
    "orbit.clipboard",
)
ITEM_SEARCH_PREFIXES = [
    "agent.ping",
    "system.",
    "vm.memory",
    "net.if.",
    *ORBIT_ITEM_PREFIXES,
    "icmpping",
    "vpn.",
    "fw.",
]
AGENT_STALE_SECONDS = 180
# A PC's clock offset (ZabbixProvider._host_now): learnt from this many new ping values, used up to CLOCK_MAX either
# way, ignored under CLOCK_MIN (normal delivery delay).
CLOCK_SAMPLES = 10
CLOCK_MAX = 900.0
CLOCK_MIN = 20.0
API_OK_SECONDS = 24 * 3600  # a firewall shows api_connected for a day after a successful API test
VALUE_TYPE_FLOAT = 0
VALUE_TYPE_UINT = 3

INTERNET_STATES = {"internet_ok", "lan_only", "offline"}
SESSION_STATES = {"active", "idle", "disconnected"}


class ZabbixError(RuntimeError):
    pass


# ---- JSON-RPC client -------------------------------------------------------------------


class ZabbixClient:
    """Minimal Zabbix 7.0 JSON-RPC client using API token auth (Authorization: Bearer)."""

    def __init__(
        self,
        url: str,
        token: str,
        *,
        timeout: float = 15.0,
        verify: bool = True,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        base = url.rstrip("/")
        if not base.endswith("api_jsonrpc.php"):
            base += "/api_jsonrpc.php"
        self.url = base
        self._token = token
        self._ids = itertools.count(1)
        self._http = httpx.Client(timeout=timeout, verify=verify, transport=transport)

    def close(self) -> None:
        self._http.close()

    def call(self, method: str, params: Any, *, auth: bool = True) -> Any:
        headers = {"Content-Type": "application/json-rpc"}
        if auth:
            headers["Authorization"] = f"Bearer {self._token}"
        payload = {"jsonrpc": "2.0", "method": method, "params": params, "id": next(self._ids)}
        try:
            resp = self._http.post(self.url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ZabbixError(f"Zabbix request {method} failed: {exc}") from exc
        if "error" in data:
            err = data["error"]
            raise ZabbixError(f"Zabbix {method}: {err.get('message', '')} {err.get('data', '')}".strip())
        return data.get("result")

    def api_version(self) -> str:
        return str(self.call("apiinfo.version", {}, auth=False))

    def host_get(self, **params: Any) -> list[dict[str, Any]]:
        base: dict[str, Any] = {"output": ["hostid", "host", "name", "status"]}
        base.update(params)
        return list(self.call("host.get", base))

    def item_get(self, **params: Any) -> list[dict[str, Any]]:
        base: dict[str, Any] = {
            "output": ["itemid", "hostid", "key_", "lastvalue", "lastclock", "value_type", "units"],
        }
        base.update(params)
        return list(self.call("item.get", base))

    def history_get(self, itemids: list[str], value_type: int, time_from: int, time_till: int) -> list[dict[str, Any]]:
        return list(
            self.call(
                "history.get",
                {
                    "output": "extend",
                    "history": value_type,
                    "itemids": itemids,
                    "time_from": time_from,
                    "time_till": time_till,
                    "sortfield": "clock",
                    "sortorder": "ASC",
                },
            )
        )

    def trend_get(self, itemids: list[str], time_from: int, time_till: int) -> list[dict[str, Any]]:
        return list(
            self.call(
                "trend.get",
                {
                    "output": ["itemid", "clock", "num", "value_min", "value_avg", "value_max"],
                    "itemids": itemids,
                    "time_from": time_from,
                    "time_till": time_till,
                },
            )
        )

    def problem_get(self, hostids: list[str]) -> list[dict[str, Any]]:
        return list(
            self.call(
                "problem.get",
                {"output": ["eventid", "objectid", "name", "severity", "clock"], "hostids": hostids, "recent": False},
            )
        )


# ---- Mapping layer (pure functions) --------------------------------------------------------


def parse_json_value(value: Any) -> Any:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return None


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clock(item: dict[str, Any]) -> datetime | None:
    try:
        c = int(item.get("lastclock") or 0)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(c, UTC) if c > 0 else None


def index_items(items: Iterable[dict[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    """hostid -> key_ -> item."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for it in items:
        out.setdefault(str(it.get("hostid")), {})[str(it.get("key_"))] = it
    return out


def health_from_problems(problems: list[dict[str, Any]]) -> str:
    """Zabbix severities: 0 not classified .. 5 disaster."""
    worst = max((int(p.get("severity", 0)) for p in problems), default=-1)
    if worst >= 4:
        return "critical"
    if worst >= 2:
        return "warning"
    return "ok"


def map_device_live(
    items: dict[str, dict[str, Any]], now: datetime, problems: list[dict[str, Any]] | None = None
) -> DeviceLive:
    live = DeviceLive()
    # SNMP-only hosts (managed switches) have no agent.ping; their ICMP ping item stands in.
    ping = items.get(KEY_PING) or items.get(KEY_ICMP)
    seen = _clock(ping) if ping else None
    fresh = seen is not None and (now - seen).total_seconds() <= AGENT_STALE_SECONDS
    if ping is None:
        live.online = "unknown"
    elif fresh and str(ping.get("lastvalue")) == "1":
        live.online = "online"
    else:
        live.online = "offline"
    live.last_seen_at = seen if ping and str(ping.get("lastvalue")) == "1" else None

    if live.online != "online":
        live.internet = "offline" if live.online == "offline" else "unknown"
        live.health = "critical" if live.online == "offline" else "unknown"
        return live

    inet = items.get(KEY_INTERNET)
    val = str(inet.get("lastvalue") or "").strip() if inet else ""
    live.internet = val if val in INTERNET_STATES else "unknown"

    up = items.get(KEY_UPTIME)
    uptime = _float(up.get("lastvalue")) if up else None
    live.uptime_seconds = int(uptime) if uptime is not None else None
    cpu = items.get(KEY_CPU)
    live.cpu_pct = round(v, 1) if cpu and (v := _float(cpu.get("lastvalue"))) is not None else None
    ram = items.get(KEY_RAM_WIN) or items.get(KEY_RAM)
    live.ram_pct = round(v, 1) if ram and (v := _float(ram.get("lastvalue"))) is not None else None

    rx = [_float(it.get("lastvalue")) for k, it in items.items() if k.startswith(KEY_NET_IN)]
    tx = [_float(it.get("lastvalue")) for k, it in items.items() if k.startswith(KEY_NET_OUT)]
    live.rx_bps = sum(v for v in rx if v is not None) if rx else None
    live.tx_bps = sum(v for v in tx if v is not None) if tx else None

    # orbit.idle: [{user, session_id, last_input_at, idle_seconds}] -> newest entry wins.
    idle = parse_json_value(items[KEY_IDLE].get("lastvalue")) if KEY_IDLE in items else None
    newest: tuple[datetime, str | None] | None = None
    for entry in idle if isinstance(idle, list) else []:
        if not isinstance(entry, dict):
            continue
        ts = parse_ts(entry.get("last_input_at"))
        if ts is not None and (newest is None or ts > newest[0]):
            newest = (ts, entry.get("user") or None)
    if newest:
        live.last_input_at, live.logged_in_user = newest
    if live.logged_in_user is None and KEY_INVENTORY in items:
        inv = parse_json_value(items[KEY_INVENTORY].get("lastvalue"))
        if isinstance(inv, dict):
            live.logged_in_user = inv.get("logged_in_user") or None
    live.users_count = users_count_from(items, now)
    live.screens_max = screens_max_from(items, now)

    busy = (live.cpu_pct or 0) > 90 or (live.ram_pct or 0) > 92
    live.health = health_from_problems(problems or [])
    if live.health == "ok" and busy:
        live.health = "warning"
    # Without the "LAN only" trigger (tag scope=internet): used on trading-only devices, where it's normal.
    live.health_lan_ok = health_from_problems([p for p in problems or [] if p.get("scope") != "internet"])
    if live.health_lan_ok == "ok" and busy:
        live.health_lan_ok = "warning"
    return live


def _str_or_none(value: Any) -> str | None:
    return str(value) if value not in (None, "") else None


def _text(value: Any) -> str:
    """A display string from agent JSON: no NUL characters, no outer spaces."""
    return str(value or "").replace("\x00", "").strip()


# Windows LicenseStatus (SoftwareLicensingProduct): 0 unlicensed, 1 licensed, 2 OOB grace, 3 OOT grace,
# 4 non-genuine grace, 5 notification, 6 extended grace.
ACTIVATION_BY_CODE = {0: "unlicensed", 1: "licensed", 2: "grace", 3: "grace", 4: "grace", 5: "notification", 6: "grace"}
_FULL_PRODUCT_KEY = re.compile(r"[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}", re.IGNORECASE)


def map_windows_activation(raw: Any) -> dict[str, Any]:
    """orbit.inventory windows_activation -> {status, status_code, channel, product, partial_key}.
    The status code wins over the status text; anything unreadable is "unknown". Only a 5-character partial key
    is kept, and anything that looks like a full product key is dropped."""
    if not isinstance(raw, dict):
        raw = {}
    code = raw.get("status_code")
    code = code if isinstance(code, int) and not isinstance(code, bool) and code in ACTIVATION_BY_CODE else None
    status = _text(raw.get("status")).lower()
    if code is not None:
        status = ACTIVATION_BY_CODE[code]
    elif status not in ACTIVATION_STATUSES:
        status = "unknown"

    def clean(value: Any, limit: int) -> str | None:
        t = _FULL_PRODUCT_KEY.sub("", _text(value)).strip()[:limit]
        return t or None

    partial = _text(raw.get("partial_key")).upper()
    return {
        "status": status,
        "status_code": code,
        "channel": clean(raw.get("channel"), 40),
        "product": clean(raw.get("product"), 120),
        "partial_key": partial if re.fullmatch(r"[A-Z0-9]{5}", partial) else None,
    }


def _opt_int(value: Any) -> int | None:
    """A whole number from agent JSON, or None (booleans and junk become None)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _physical_disk(d: dict[str, Any]) -> dict[str, Any]:
    """One physical disk from orbit.inventory.physical_disks, with health/SMART fields (agent 0.2.3+).
    Missing fields stay absent/None so app/disk_health.py can tell "healthy" apart from "not reported"."""
    out: dict[str, Any] = {
        "model": _str_or_none(d.get("model")),
        "serial": _str_or_none(d.get("serial")),
        "size_gb": float(d.get("size_gb") or 0),
        "media": str(d.get("media") or "unknown")[:16],
    }
    if "health" in d:
        health = str(d.get("health") or "unknown").lower()
        out["health"] = health if health in ("healthy", "warning", "unhealthy", "unknown") else "unknown"
        out["operational_status"] = _str_or_none(d.get("operational_status"))
        predict = d.get("predict_failure")
        out["predict_failure"] = bool(predict) if isinstance(predict, bool) else None
        out["temperature_c"] = _opt_int(d.get("temperature_c"))
        out["wear_pct"] = _opt_int(d.get("wear_pct"))
        out["power_on_hours"] = _opt_int(d.get("power_on_hours"))
        out["read_errors"] = _opt_int(d.get("read_errors"))
        out["write_errors"] = _opt_int(d.get("write_errors"))
    return out


def map_inventory(items: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Cached inventory fields for a Device from the orbit.* JSON items (see docs/zabbix-items.md).
    Missing items are left out. Extra keys: device_key (identity) and serial (display)."""
    out: dict[str, Any] = {}
    inv = parse_json_value(items[KEY_INVENTORY].get("lastvalue")) if KEY_INVENTORY in items else None
    if isinstance(inv, dict):
        os_ = inv.get("os") or {}
        bios_serial = str(inv.get("bios_serial") or "").strip()
        placeholder = bool(inv.get("bios_serial_is_placeholder")) or not bios_serial
        device_key = str(inv.get("device_key") or "").strip()
        out["hardware"] = {
            "manufacturer": inv.get("manufacturer") or "",
            "model": inv.get("model") or "",
            "cpu": inv.get("cpu") or "",
            "cpu_cores": int(inv.get("cpu_cores") or 0),
            "ram_gb": float(inv.get("ram_gb") or 0),
            "disks": [
                {
                    "name": str(d.get("name", "")),
                    "size_gb": float(d.get("size_gb") or 0),
                    "free_gb": float(d.get("free_gb") or 0),
                    "media": str(d.get("media") or "unknown"),
                }
                for d in inv.get("disks") or []
                if isinstance(d, dict)
            ],
            # Physical disks with SMART/health (agent 0.2.3+; see app/disk_health.py). Older agents omit these.
            "physical_disks": [_physical_disk(d) for d in inv.get("physical_disks") or [] if isinstance(d, dict)],
            "bios_serial": bios_serial,
            "chassis": str(inv.get("chassis") or "")[:20],
            # Agent 0.2.4: monitors, keyboards / mice, printers, cable or Wi-Fi (only the keys the agent sent).
            **pc_inventory.hardware_fields(inv),
        }
        out["os"] = {
            "name": os_.get("name") or "",
            "version": os_.get("display_version") or os_.get("version") or "",
            "build": str(os_.get("build") or ""),
            "install_date": _str_or_none(os_.get("install_date")),
            "last_boot_at": _str_or_none(os_.get("last_boot_at")),
        }
        if "windows_activation" in inv:  # agent 0.2.1+; older agents send nothing ("not reported")
            out["os"]["windows_activation"] = map_windows_activation(inv.get("windows_activation"))
        out["os_product_type"] = str(os_.get("product_type") or "")
        if linux_os.os_family(os_) == "linux":
            # The Linux agent (app/linux.py): the family, the kernel and the desktop environment are kept; whether it
            # has a desktop at all feeds the type guess (os_desktop, not stored).
            desktop = os_.get("desktop")
            out["os"].update(
                family="linux",
                kernel=_str_or_none(os_.get("kernel")),
                desktop=(_text(desktop)[:60] or None) if isinstance(desktop, str) else None,
            )
            out["os_desktop"] = linux_os.desktop_signal(os_)
        # Clip agent strings to the column sizes: PostgreSQL rejects longer values (SQLite would not).
        if device_key:
            out["device_key"] = device_key[:128]
        if bios_serial and not placeholder:
            out["serial"] = bios_serial[:128]
        elif device_key:
            out["serial"] = device_key[:128]
        if inv.get("agent_version"):
            out["agent_version"] = str(inv["agent_version"])[:32]
        if inv.get("mesh_node_id"):
            out["mesh_node_id"] = str(inv["mesh_node_id"])[:128]
        # Agent 0.3.0+: this PC is a copy of the PC with that key (a cloned disk image); its agent renews its Orbit
        # identity by itself (identity_renewed). Kept with the hardware for the Pending note (device_identity.py).
        copied = inv.get("copied_from")
        if isinstance(copied, str) and copied.strip():
            out["copied_from"] = copied.strip()[:128]
            out["hardware"]["copied_from"] = out["copied_from"]
            out["hardware"]["identity_renewed"] = bool(inv.get("identity_renewed"))
        # Can Orbit wake it from sleep (orbit.power): the wired card's wake settings, sleep states, the last sleep/wake.
        wake_value = wake.clean(parse_json_value(items[KEY_POWER].get("lastvalue"))) if KEY_POWER in items else None
        if wake_value is not None:
            clock = _clock(items[KEY_POWER])
            wake_value["as_of"] = clock.strftime("%Y-%m-%dT%H:%M:%SZ") if clock else None
            out["hardware"]["wake"] = wake_value
        # Request 142, PC Helper 0.7.3: what Orbit Doctor checked and repaired on the PC (app/orbit_doctor.py).
        doctor = (
            orbit_doctor.clean(parse_json_value(items[KEY_DOCTOR].get("lastvalue"))) if KEY_DOCTOR in items else None
        )
        if doctor is not None:
            out["hardware"]["doctor"] = doctor

    ips = parse_json_value(items[KEY_IPS].get("lastvalue")) if KEY_IPS in items else None
    if isinstance(ips, list):
        out["ips"] = [
            {
                "interface": str(i.get("interface") or ""),
                # Adapter description (e.g. "Fortinet SSL VPN Virtual Ethernet Adapter"): used to skip VPN
                # adapters when listing the office networks (agent_networks.py).
                "description": str(i.get("description") or "")[:160],
                "ip": str(i.get("ip") or ""),
                "prefix": int(i.get("prefix") or 0),
                "mac": str(i.get("mac") or ""),
                "gateway": i.get("gateway") or None,
                "dhcp": bool(i.get("dhcp")),
            }
            for i in ips
            if isinstance(i, dict) and i.get("ip")
        ]
    sw = parse_json_value(items[KEY_SOFTWARE].get("lastvalue")) if KEY_SOFTWARE in items else None
    if isinstance(sw, list):
        # Some installers write registry values with trailing NUL characters (e.g. "Mesh Agent\u0000").
        out["software"] = [
            {
                "name": _text(s.get("name")),
                "version": _text(s.get("version")),
                "publisher": _text(s.get("publisher")),
                "installed_on": _str_or_none(s.get("installed_on")),
            }
            for s in sw
            if isinstance(s, dict) and _text(s.get("name"))
        ]
    ports = parse_json_value(items[KEY_PORTS].get("lastvalue")) if KEY_PORTS in items else None
    if isinstance(ports, list):
        out["open_ports"] = [
            {
                "proto": str(p.get("proto") or "tcp").lower(),
                "port": int(p.get("port") or 0),
                "address": str(p.get("address") or ""),
                "process": str(p.get("process") or ""),
            }
            for p in ports
            if isinstance(p, dict) and str(p.get("proto") or "tcp").lower() in ("tcp", "udp")
        ]
    sec = parse_json_value(items[KEY_SECURITY].get("lastvalue")) if KEY_SECURITY in items else None
    # The Linux agent says "platform": "linux" in orbit.security too (it can arrive before the first inventory).
    linux = (out.get("os") or {}).get("family") == "linux" or (
        isinstance(sec, dict)
        and (
            sec.get("platform") == "linux"
            or any(k in sec for k in ("linux_updates", "linux_firewall", "luks", "sudo_members"))
        )
    )
    if isinstance(sec, dict) and linux:
        # Linux: pending package updates, the firewall, LUKS and the sudo / wheel members (app/linux.py). No
        # antivirus or Windows Update there.
        out["security"] = {"antivirus": None, "windows_update": None, **linux_os.security_fields(sec)}
    elif isinstance(sec, dict):
        av = sec.get("antivirus")
        wu = sec.get("windows_update")
        out["security"] = {
            "antivirus": (
                {
                    "name": str(av.get("name") or ""),
                    "enabled": bool(av.get("enabled")),
                    "up_to_date": bool(av.get("up_to_date")),
                }
                if isinstance(av, dict)
                else None
            ),
            "windows_update": (
                {
                    "pending_count": int(wu["pending_count"]) if wu.get("pending_count") is not None else None,
                    "last_installed_at": _str_or_none(wu.get("last_installed_at")),
                }
                if isinstance(wu, dict)
                else None
            ),
            # Agent 0.2.4: BitLocker, local admins, screen lock, Windows Firewall (only the keys the agent sent).
            **pc_inventory.security_fields(sec),
        }
        # T11: antivirus versus PC Helper (orbit.antivirus), only with the security status it belongs to.
        av_watch = (
            orbit_av.clean(parse_json_value(items[KEY_ANTIVIRUS].get("lastvalue"))) if KEY_ANTIVIRUS in items else None
        )
        if av_watch is not None:
            out["security"]["orbit_av"] = av_watch
    return out


def map_sessions(value: Any) -> list[LiveSession]:
    data = parse_json_value(value)
    if not isinstance(data, list):
        return []
    out: list[LiveSession] = []
    for s in data:
        if not isinstance(s, dict):
            continue
        logon = parse_ts(s.get("logon_at"))
        if logon is None or s.get("session_id") is None:
            continue
        state = str(s.get("state") or "active").lower()
        out.append(
            LiveSession(
                session_id=int(s["session_id"]),
                username=str(s.get("username") or "")[:128],
                state=state if state in SESSION_STATES else "active",
                logon_at=logon,
                client_name=str(s.get("client_name"))[:128] if s.get("client_name") else None,
                client_ip=str(s.get("client_ip"))[:64] if s.get("client_ip") else None,
                idle_seconds=int(s["idle_seconds"]) if s.get("idle_seconds") is not None else None,
                connect_at=parse_ts(s.get("connect_at")),
                disconnect_at=parse_ts(s.get("disconnect_at")),
                last_input_at=parse_ts(s.get("last_input_at")),
                processes=[
                    LiveProcess(
                        name=str(p.get("name") or ""),
                        title=p.get("title") or None,
                        cpu_pct=_float(p.get("cpu_pct")),
                        mem_mb=_float(p.get("mem_mb")),
                    )
                    for p in s.get("processes") or []
                    if isinstance(p, dict)
                ],
            )
        )
    return out


def _fresh(item: dict[str, Any] | None, now: datetime) -> bool:
    clock = _clock(item) if item else None
    return clock is not None and (now - clock).total_seconds() <= AGENT_STALE_SECONDS


def _nonneg(value: Any, digits: int = 1) -> float | None:
    v = _float(value)
    return round(max(0.0, v), digits) if v is not None else None


MAX_SCREENS = 16


def map_screens(value: Any) -> list[LiveScreen] | None:
    """orbit.users `screens`: [{w, h, primary}] from the session helper. None = not sent (older agent / helper) or
    nothing usable; entries that are not objects or have no sensible size are skipped (read with .get())."""
    if not isinstance(value, list):
        return None
    out: list[LiveScreen] = []
    for s in value[:MAX_SCREENS]:
        if not isinstance(s, dict):
            continue
        w, h = _int(s.get("w")), _int(s.get("h"))
        if w is None or h is None or not (0 < w <= 65535 and 0 < h <= 65535):
            continue
        out.append(LiveScreen(w=w, h=h, primary=s.get("primary") is True))
    return out or None


def map_users(value: Any) -> LiveUsers | None:
    """orbit.users: {v, collected_at, cpu_count, mem_total_mb, gpu, users:[...]} (docs/zabbix-items.md).
    None when the value is not such an object."""
    data = parse_json_value(value)
    if not isinstance(data, dict) or not isinstance(data.get("users"), list):
        return None
    users: list[LiveUser] = []
    for u in data["users"]:
        if not isinstance(u, dict) or _int(u.get("session_id")) is None:
            continue
        state = str(u.get("state") or "active").lower()
        conns = _int(u.get("connections"))
        users.append(
            LiveUser(
                session_id=int(u["session_id"]),
                username=str(u.get("username") or "")[:128],
                state=state if state in SESSION_STATES else "active",
                logon_at=parse_ts(u.get("logon_at")),
                connect_at=parse_ts(u.get("connect_at")),
                disconnect_at=parse_ts(u.get("disconnect_at")),
                last_input_at=parse_ts(u.get("last_input_at")),
                domain=_str_or_none(u.get("domain")),
                client_name=str(u.get("client_name"))[:128] if u.get("client_name") else None,
                client_ip=str(u.get("client_ip"))[:64] if u.get("client_ip") else None,
                idle_seconds=_int(u.get("idle_seconds")),
                cpu_pct=_nonneg(u.get("cpu_pct")),
                mem_mb=_nonneg(u.get("mem_mb")),
                process_count=_int(u.get("process_count")),
                disk_read_bps=_nonneg(u.get("disk_read_bps"), 0),
                disk_write_bps=_nonneg(u.get("disk_write_bps"), 0),
                gpu_pct=_nonneg(u.get("gpu_pct")),
                connections=max(0, conns) if conns is not None else None,
                top_apps=[
                    LiveApp(
                        name=str(a.get("name") or "")[:128],
                        count=_int(a.get("count")) or 1,
                        cpu_pct=_nonneg(a.get("cpu_pct")),
                        mem_mb=_nonneg(a.get("mem_mb")),
                    )
                    for a in u.get("top_apps") or []
                    if isinstance(a, dict) and a.get("name")
                ][:8],
                processes=[
                    LiveProcess(
                        name=str(p.get("name") or ""),
                        title=p.get("title") or None,
                        cpu_pct=_float(p.get("cpu_pct")),
                        mem_mb=_float(p.get("mem_mb")),
                    )
                    for p in u.get("processes") or []
                    if isinstance(p, dict)
                ],
                # Agent 0.3.0 (null: an older helper or none); older agents don't send the key.
                helper_version=(_str_or_none(u.get("helper_version")) or "")[:32] or None,
                helper_reported="helper_version" in u,
                station=(_str_or_none(u.get("winstation")) or "")[:32] or None,
                screens=map_screens(u.get("screens")),
            )
        )
    cpu_count = _int(data.get("cpu_count"))
    mem = _float(data.get("mem_total_mb"))
    gpu = data.get("gpu")
    window = _float(data.get("cpu_window_s"))
    return LiveUsers(
        cpu_count=cpu_count if cpu_count and cpu_count > 0 else None,
        mem_total_mb=mem if mem and mem > 0 else None,
        gpu_available=gpu if isinstance(gpu, bool) else None,
        collected_at=parse_ts(data.get("collected_at")),
        users=users,
        cpu_window_s=round(window, 1) if window is not None and window > 0 else None,
    )


def users_count_from(items: dict[str, dict[str, Any]], now: datetime) -> int | None:
    """Logged-in users now: the dependent orbit.users.count item, else the length of orbit.users.
    None without a fresh value."""
    count_item = items.get(KEY_USERS_COUNT)
    if _fresh(count_item, now) and (n := _int(count_item.get("lastvalue") if count_item else None)) is not None:
        return max(0, n)
    users_item = items.get(KEY_USERS)
    if _fresh(users_item, now) and users_item is not None:
        lu = map_users(users_item.get("lastvalue"))
        return len(lu.users) if lu is not None else None
    return None


def screens_max_from(items: dict[str, dict[str, Any]], now: datetime) -> int | None:
    """The most screens any session reports in a fresh orbit.users value; None when none does (older agents)."""
    item = items.get(KEY_USERS)
    if not _fresh(item, now) or item is None:
        return None
    raw = item.get("lastvalue")
    if not isinstance(raw, str) or '"screens"' not in raw:
        return None  # cheap check first: most values come from agents that don't send screens
    lu = map_users(raw)
    counts = [len(u.screens) for u in lu.users if u.screens] if lu is not None else []
    return max(counts) if counts else None


def map_logons(value: Any) -> list[LiveLogon]:
    """orbit.logons: [{at, event, user, domain, logon_type, source_ip, source_host, logon_id}] (+ `method` from the
    Linux agent: its SSH logons are stored as linux.SSH_LOGON_TYPE, never as Remote Desktop)."""
    data = parse_json_value(value)
    if not isinstance(data, list):
        return []
    out: list[LiveLogon] = []
    for e in data:
        if not isinstance(e, dict):
            continue
        at = parse_ts(e.get("at"))
        event = str(e.get("event") or "").lower()
        user = str(e.get("user") or "").strip()
        if at is None or event not in LOGON_EVENT_KINDS or not user:
            continue
        lt = e.get("logon_type")
        try:
            logon_type = int(lt) if lt is not None else None
        except (TypeError, ValueError):
            logon_type = None
        logon_type = linux_os.logon_type_for(logon_type, e.get("method"))
        out.append(
            LiveLogon(
                at=at,
                event=event,
                username=user,
                domain=_str_or_none(e.get("domain")),
                logon_type=logon_type,
                source_ip=_str_or_none(e.get("source_ip")),
                source_host=_str_or_none(e.get("source_host")),
                logon_id=str(e.get("logon_id") or ""),
                session_id=_session_number(e.get("session_id")) if event in ("lock", "unlock") else None,
            )
        )
    return out


def _session_number(value: Any) -> int | None:
    """A Windows session number (0..65535) from orbit.logons / a push; None for anything else."""
    if isinstance(value, bool):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if 0 <= n <= 65535 else None


def _norm_ip(value: Any) -> str:
    text = str(value or "").strip()
    try:
        return ipaddress.ip_address(text).compressed
    except ValueError:
        return text


def map_outside(items: Iterable[dict[str, Any]], now: datetime) -> dict[str, StaticIpCheck]:
    """orbit.outside items (normally one, from the outside-checker PC) -> normalized IP -> StaticIpCheck.

    Value: {checked_at, source_public_ip, targets:[{ip, ping_ok, ping_ms, ports:[{port, open}]}]}.
    An IP counts as answering when the ping works or any listed TCP port is open (many firewalls drop
    ping on the WAN side). latency_ms is the ping time. Values older than OUTSIDE_STALE_SECONDS are
    ignored; with several checkers the newest value wins per IP."""
    fresh: list[tuple[datetime, dict[str, Any]]] = []
    for it in items:
        clock = _clock(it)
        if clock is None or (now - clock).total_seconds() > OUTSIDE_STALE_SECONDS:
            continue
        fresh.append((clock, it))
    out: dict[str, StaticIpCheck] = {}
    for _, it in sorted(fresh, key=lambda x: x[0]):
        data = parse_json_value(it.get("lastvalue"))
        targets = data.get("targets") if isinstance(data, dict) else None
        for t in targets if isinstance(targets, list) else []:
            if not isinstance(t, dict) or not t.get("ip"):
                continue
            ping_ok = t.get("ping_ok") is True
            ports = t.get("ports") if isinstance(t.get("ports"), list) else []
            port_open = any(isinstance(p, dict) and p.get("open") is True for p in ports)
            ms = _float(t.get("ping_ms")) if ping_ok else None
            ip = _norm_ip(t["ip"])
            out[ip] = StaticIpCheck(
                ip=ip, outside_ok=ping_ok or port_open, latency_ms=round(ms, 1) if ms is not None else None
            )
    return out


def map_line_live(
    line: Line,
    items: dict[str, dict[str, Any]],
    probe_items: dict[str, dict[str, Any]],
    outside: dict[str, StaticIpCheck] | None = None,
) -> LineLive:
    """Inside view from the line host's simple checks; outside view per static IP from the outside checker
    (orbit.outside, see map_outside), else from the optional cloud probe host's icmpping[<ip>] items."""
    lv = LineLive()
    ping = items.get(KEY_ICMP)
    if ping is not None:
        lv.inside_ok = str(ping.get("lastvalue")) == "1"
    sec = items.get(KEY_ICMP_SEC)
    if sec is not None and (v := _float(sec.get("lastvalue"))) is not None:
        lv.latency_ms = round(v * 1000, 1)
    loss = items.get(KEY_ICMP_LOSS)
    if loss is not None and (v := _float(loss.get("lastvalue"))) is not None:
        lv.loss_pct = round(v, 1)
    rx = [_float(it.get("lastvalue")) for k, it in items.items() if k.startswith(KEY_NET_IN)]
    tx = [_float(it.get("lastvalue")) for k, it in items.items() if k.startswith(KEY_NET_OUT)]
    lv.rx_bps = sum(v for v in rx if v is not None) if rx else None
    lv.tx_bps = sum(v for v in tx if v is not None) if tx else None

    for ip in line.static_ips or []:
        seen = (outside or {}).get(_norm_ip(ip))
        if seen is not None:
            lv.static_ip_checks.append(StaticIpCheck(ip=ip, outside_ok=seen.outside_ok, latency_ms=seen.latency_ms))
            continue
        p = probe_items.get(f"{KEY_ICMP}[{ip}]")
        s = probe_items.get(f"{KEY_ICMP_SEC}[{ip}]")
        ok = None if p is None else str(p.get("lastvalue")) == "1"
        lat = _float(s.get("lastvalue")) if s is not None else None
        lv.static_ip_checks.append(
            StaticIpCheck(ip=ip, outside_ok=ok, latency_ms=round(lat * 1000, 1) if ok and lat is not None else None)
        )
    known = [c.outside_ok for c in lv.static_ip_checks if c.outside_ok is not None]
    lv.outside_ok = any(known) if known else None

    if lv.inside_ok is None and lv.outside_ok is None:
        lv.state = "unknown"
    elif lv.inside_ok is False and not lv.outside_ok:
        lv.state = "down"
    elif (
        lv.inside_ok is False
        or lv.outside_ok is False
        or (known and not all(known))
        or (lv.loss_pct or 0) > 5
        or (lv.latency_ms or 0) > 150
    ):
        lv.state = "degraded"
    else:
        lv.state = "up"
    return lv


def map_firewall_live(
    fw: Firewall,
    items: dict[str, dict[str, Any]],
    host: dict[str, Any] | None,
    problems: list[dict[str, Any]],
    wans: list[WanLive],
) -> FirewallLive:
    """Firewall stats from the brand's SNMP template items (key -> item of one host). The per-brand key
    table, WAN mapping and health rules are in zabbix_firewall.py."""
    return fwmap.map_firewall(fw, fwmap.index_firewall_items(list(items.values())), host, problems, wans)


def _int(value: Any) -> int | None:
    f = _float(value)
    return int(f) if f is not None else None


def _lldp_is_switch(caps: Any) -> bool:
    """LLDP system capabilities (names from lldpRemSysCapEnabled). IP phones also advertise
    "bridge", so a telephone is not counted as a switch."""
    names = {str(c).lower() for c in caps} if isinstance(caps, list) else set()
    return "bridge" in names and "telephone" not in names


def map_switch_live(items: dict[str, dict[str, Any]], now: datetime) -> SwitchLive | None:
    """Port table of one switch host. Port list from orbit.switch.ports (IF-MIB, incl. disabled ports),
    traffic/errors/status from the generic interface discovery items (joined on ifIndex), MACs from
    orbit.switch.fdb (BRIDGE-MIB/Q-BRIDGE-MIB) and neighbours from orbit.switch.lldp (LLDP-MIB).
    Shapes: docs/zabbix-items.md and infra/zabbix/orbit-switch-snmp.yaml. None when there is no data."""
    by_index: dict[int, SwitchPortLive] = {}
    descr: dict[int, str] = {}
    port_item = items.get(KEY_SW_PORTS)
    raw = parse_json_value(port_item.get("lastvalue")) if port_item else None
    listed = isinstance(raw, list)
    for p in raw if isinstance(raw, list) else []:
        if not isinstance(p, dict) or (idx := _int(p.get("index"))) is None:
            continue
        if_type = _int(p.get("type")) or 0
        if if_type and if_type not in PHYSICAL_IF_TYPES:
            continue
        oper = _int(p.get("oper")) == 1
        speed = _int(p.get("speed_mbps"))
        by_index[idx] = SwitchPortLive(
            index=idx,
            name=str(p.get("name") or p.get("descr") or f"Port {idx}")[:64],
            alias=str(p.get("alias") or "")[:128],
            admin_up=_int(p.get("admin")) != 2,
            oper_up=oper,
            speed_mbps=speed if oper and speed else None,
        )
        descr[idx] = str(p.get("descr") or "")
    for key, it in items.items():
        m = IF_ITEM_RE.match(key)
        if m is None:
            continue
        kind, is_err, idx = m.group(1), bool(m.group(2)), int(m.group(3))
        port = by_index.get(idx)
        if port is None:
            if listed:
                continue  # not a physical port (VLAN, LAG, CPU...)
            port = by_index.setdefault(idx, SwitchPortLive(index=idx, name=f"Port {idx}"))
        v = _float(it.get("lastvalue"))
        if kind == "in":
            port.errors_in, port.rx_bps = (v, port.rx_bps) if is_err else (port.errors_in, v)
        elif kind == "out":
            port.errors_out, port.tx_bps = (v, port.tx_bps) if is_err else (port.errors_out, v)
        elif kind == "status" and not listed:
            port.oper_up = v == 1
        elif kind == "speed" and port.speed_mbps is None and v:
            port.speed_mbps = int(v / 1_000_000) if v >= 1_000_000 else int(v)
    for port in by_index.values():
        if not port.oper_up:
            port.speed_mbps = None

    fdb_item = items.get(KEY_SW_FDB)
    fdb = parse_json_value(fdb_item.get("lastvalue")) if fdb_item else None
    base: dict[int, int] = {}
    if isinstance(fdb, dict):
        for k, v in (fdb.get("base_ports") or {}).items():
            if (bk := _int(k)) is not None and (bv := _int(v)) is not None:
                base[bk] = bv
        for e in fdb.get("fdb") or []:
            if not isinstance(e, dict) or not e.get("mac") or not (bp := _int(e.get("port"))):
                continue
            port = by_index.get(base.get(bp, bp))
            if port is not None and str(e["mac"]).upper() not in port.macs:
                port.macs.append(str(e["mac"]).upper())

    lldp_item = items.get(KEY_SW_LLDP)
    lldp = parse_json_value(lldp_item.get("lastvalue")) if lldp_item else None
    if isinstance(lldp, dict):
        local = {k2: v for k, v in (lldp.get("local_ports") or {}).items() if (k2 := _int(k)) is not None}
        for n in lldp.get("neighbors") or []:
            if not isinstance(n, dict) or (lp := _int(n.get("local_port"))) is None:
                continue
            port = _lldp_local_port(lp, local.get(lp), by_index, descr, base)
            if port is None:
                continue
            port.neighbor = str(n.get("sys_name") or n.get("port_id") or "")[:128] or None
            port.neighbor_is_switch = _lldp_is_switch(n.get("caps"))

    model = None
    for key in (KEY_SW_MODEL, "system.hw.model", "system.descr[sysDescr.0]"):
        text = str((items.get(key) or {}).get("lastvalue") or "").strip()
        if text:
            model = text.splitlines()[0][:80]
            break
    descr_text = str((items.get("system.descr[sysDescr.0]") or {}).get("lastvalue") or "")
    fw_match = SW_FIRMWARE_RE.search(descr_text)
    firmware = fw_match.group(1)[:40] if fw_match else None
    uptime = None
    for key in ("system.hw.uptime[hrSystemUptime.0]", "system.net.uptime[sysUpTime.0]", KEY_UPTIME):
        if key in items and (u := _float(items[key].get("lastvalue"))) is not None and u > 0:
            uptime = int(u)
            break
    if not by_index and model is None:
        return None
    clock = _clock(port_item) if port_item else None
    if clock is not None and (now - clock).total_seconds() > SWITCH_STALE_SECONDS:
        # The switch stopped answering: never show old link states as live.
        for port in by_index.values():
            port.oper_up, port.speed_mbps, port.rx_bps, port.tx_bps, port.macs = False, None, None, None, []
        uptime = None
    return SwitchLive(
        model=model, uptime_seconds=uptime, ports=sorted(by_index.values(), key=lambda p: p.index), firmware=firmware
    )


def _lldp_local_port(
    num: int,
    info: Any,
    by_index: dict[int, SwitchPortLive],
    descr: dict[int, str],
    base: dict[int, int],
) -> SwitchPortLive | None:
    """lldpRemLocalPortNum is not always the ifIndex: match the local port id/description to
    ifName/ifDescr first, then try the number as ifIndex, then as a bridge port."""
    if isinstance(info, dict):
        wanted = {str(info.get(k) or "").strip().lower() for k in ("id", "desc")} - {""}
        for idx, port in by_index.items():
            if {port.name.lower(), descr.get(idx, "").lower()} & wanted:
                return port
    return by_index.get(num) or by_index.get(base.get(num, -1))


def _code(table: dict[str, int], normalize: Any, value: Any, default: str) -> int:
    try:
        return table[normalize(str(value or default))]
    except ValueError:
        return table[default]


def snmp_details(snmp: dict[str, Any], default_version: str = "2c") -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The SNMP interface `details` and the host macros that hold the user and passwords (secret text, never
    readable back through the API). SNMPv3 security level: authPriv with both passwords, authNoPriv with the
    auth password only, else noAuthNoPriv."""
    macros: list[dict[str, Any]] = []
    if str(snmp.get("version") or default_version) == "3":
        auth, priv = snmp.get("auth_passphrase"), snmp.get("priv_passphrase")
        details: dict[str, Any] = {
            "version": 3,
            "bulk": 1,
            "securityname": "{$ORBIT.SNMPV3.USER}",
            "securitylevel": 2 if auth and priv else (1 if auth else 0),
            "contextname": "",
        }
        macros.append({"macro": "{$ORBIT.SNMPV3.USER}", "value": str(snmp.get("security_name") or ""), "type": 0})
        if auth:
            details["authprotocol"] = _code(
                SNMP_AUTH_PROTOCOLS, fwsnmp.normalize_auth, snmp.get("auth_protocol"), "sha256"
            )
            details["authpassphrase"] = "{$ORBIT.SNMPV3.AUTH}"
            macros.append({"macro": "{$ORBIT.SNMPV3.AUTH}", "value": str(auth), "type": 1})
        if auth and priv:
            details["privprotocol"] = _code(
                SNMP_PRIV_PROTOCOLS, fwsnmp.normalize_priv, snmp.get("priv_protocol"), "aes128"
            )
            details["privpassphrase"] = "{$ORBIT.SNMPV3.PRIV}"
            macros.append({"macro": "{$ORBIT.SNMPV3.PRIV}", "value": str(priv), "type": 1})
    else:
        details = {"version": 2, "bulk": 1, "community": "{$SNMP_COMMUNITY}"}
        if snmp.get("community"):
            macros.append({"macro": "{$SNMP_COMMUNITY}", "value": str(snmp["community"]), "type": 1})
    return details, macros


def switch_host_payload(
    hostname: str, ip: str, snmp: dict[str, Any], templateids: list[str], groupid: str
) -> dict[str, Any]:
    """host.create parameters for a switch: one SNMP interface, templates, secret macros."""
    details, macros = snmp_details(snmp, default_version="2c")
    return {
        "host": re.sub(r"[^0-9A-Za-z_. -]", "-", hostname).strip()[:128] or "switch",
        "name": hostname[:128],
        "groups": [{"groupid": groupid}],
        "templates": [{"templateid": t} for t in templateids],
        "interfaces": [
            {
                "type": 2,
                "main": 1,
                "useip": 1,
                "ip": ip,
                "dns": "",
                "port": str(int(snmp.get("port") or 161)),
                "details": details,
            }
        ],
        "macros": macros,
        "tags": [{"tag": "orbit", "value": "switch"}],
    }


def ensure_switch_host(
    client: ZabbixClient,
    hostname: str,
    ip: str,
    snmp: dict[str, Any] | None,
    templates: list[str],
    group: str,
) -> str:
    """Link to the Zabbix host with this name, or create it (SNMP interface + templates). Returns the host id."""
    snmp = dict(snmp or {})
    technical = re.sub(r"[^0-9A-Za-z_. -]", "-", hostname).strip()[:128]
    existing = client.host_get(filter={"host": [technical]})
    if existing:
        return str(existing[0]["hostid"])
    names = list(templates)
    vendor = str(snmp.get("vendor_template") or "").strip()
    if vendor:
        names = [vendor] + [t for t in names if t != SWITCH_TEMPLATES_DEFAULT[0]]
    found = client.call("template.get", {"output": ["templateid", "host"], "filter": {"host": names}}) or []
    missing = [n for n in names if n not in {str(t.get("host")) for t in found}]
    if missing:
        raise ZabbixError(
            "Template not found in Zabbix: "
            + ", ".join(missing)
            + ". Import infra/zabbix/orbit-switch-snmp.yaml (and the vendor template) first."
        )
    groups = client.call("hostgroup.get", {"output": ["groupid", "name"], "filter": {"name": [group]}}) or []
    if groups:
        groupid = str(groups[0]["groupid"])
    else:
        groupid = str(client.call("hostgroup.create", {"name": group})["groupids"][0])
    payload = switch_host_payload(hostname, ip, snmp, [str(t["templateid"]) for t in found], groupid)
    result = client.call("host.create", payload)
    return str(result["hostids"][0])


# ---- Firewalls: the SNMP host Orbit keeps in Zabbix -------------------------------------------------------
# A firewall with SNMP settings in Orbit gets host "orbit-fw-<id>" (visible name "Firewall <name>", group
# Orbit/Firewalls, tag orbit=firewall) with one SNMP interface on its management IP, the brand template and
# the user/passwords as secret host macros. A host made by hand in Zabbix (SNMP interface IP = mgmt_ip) is
# used as it is and never changed or deleted by Orbit.

FIREWALL_HOST_OUTPUT = ["hostid", "host", "name", "status"]
FIREWALL_IFACE_OUTPUT = ["interfaceid", "type", "main", "useip", "ip", "dns", "port", "details", "available", "error"]


def firewall_host_name(fw: Firewall) -> str:
    return f"orbit-fw-{fw.id}"


def is_orbit_firewall_host(host: dict[str, Any], fw: Firewall) -> bool:
    tagged = any(t.get("tag") == "orbit" and t.get("value") == "firewall" for t in host.get("tags") or [])
    return tagged and str(host.get("host")) == firewall_host_name(fw)


def find_orbit_firewall_host(client: ZabbixClient, fw: Firewall) -> dict[str, Any] | None:
    """Orbit's own host of this firewall: the saved host id first, then the name orbit-fw-<id>."""
    params: dict[str, Any] = {
        "output": FIREWALL_HOST_OUTPUT,
        "selectTags": ["tag", "value"],
        "selectInterfaces": FIREWALL_IFACE_OUTPUT,
    }
    hosts = client.host_get(hostids=[fw.zabbix_host_id], **params) if fw.zabbix_host_id else []
    if not any(is_orbit_firewall_host(h, fw) for h in hosts):
        hosts = client.host_get(filter={"host": [firewall_host_name(fw)]}, **params)
    return next((h for h in hosts if is_orbit_firewall_host(h, fw)), None)


def firewall_interface(fw: Firewall, snmp: dict[str, Any]) -> dict[str, Any]:
    details, _ = snmp_details(snmp, default_version="3")
    return {
        "type": 2,
        "main": 1,
        "useip": 1,
        "ip": fw.mgmt_ip,
        "dns": "",
        "port": str(int(snmp.get("port") or 161)),
        "details": details,
    }


def firewall_host_payload(fw: Firewall, snmp: dict[str, Any], templateid: str, groupid: str) -> dict[str, Any]:
    _, macros = snmp_details(snmp, default_version="3")
    return {
        "host": firewall_host_name(fw),
        "name": f"Firewall {fw.name}"[:128],
        "groups": [{"groupid": groupid}],
        "templates": [{"templateid": templateid}],
        "interfaces": [firewall_interface(fw, snmp)],
        "macros": macros,
        "tags": _firewall_tags(fw),
    }


def _firewall_tags(fw: Firewall) -> list[dict[str, str]]:
    return [
        {"tag": "orbit", "value": "firewall"},
        {"tag": "brand", "value": fw.brand},
        {"tag": "firewall_id", "value": str(fw.id)},
    ]


def _same_interface(have: dict[str, Any], want: dict[str, Any]) -> bool:
    if str(have.get("ip")) != want["ip"] or str(have.get("port")) != want["port"]:
        return False
    if str(have.get("useip")) not in ("1", "") or str(have.get("main")) not in ("1", ""):
        return False
    have_details = have.get("details") if isinstance(have.get("details"), dict) else {}
    return all(str(have_details.get(k, "")) == str(v) for k, v in want["details"].items())


def ensure_firewall_host(
    client: ZabbixClient, fw: Firewall, snmp: dict[str, Any], group: str = FIREWALL_GROUP_DEFAULT
) -> str | None:
    """Create or update Orbit's SNMP host of this firewall. Returns its host id, or None when a host made by hand
    already polls the firewall's address (Orbit leaves it alone and keeps finding it by IP)."""
    own = find_orbit_firewall_host(client, fw)
    want = firewall_interface(fw, snmp)
    _, macros = snmp_details(snmp, default_version="3")
    if own is not None:
        hostid = str(own["hostid"])
        client.call(
            "host.update",
            {"hostid": hostid, "name": f"Firewall {fw.name}"[:128], "macros": macros, "tags": _firewall_tags(fw)},
        )
        snmp_ifaces = [i for i in own.get("interfaces") or [] if str(i.get("type")) == "2"]
        current = next((i for i in snmp_ifaces if str(i.get("main")) == "1"), snmp_ifaces[0] if snmp_ifaces else None)
        if current is None:
            client.call("hostinterface.create", {**want, "hostid": hostid})
        elif not _same_interface(current, want):
            # Only when something changed: rewriting an unchanged interface would restart its availability check.
            client.call("hostinterface.update", {**want, "interfaceid": str(current["interfaceid"])})
        return hostid
    by_ip = client.call("hostinterface.get", {"output": ["hostid", "ip"], "filter": {"ip": [fw.mgmt_ip], "type": 2}})
    if by_ip:
        return None
    template = FIREWALL_TEMPLATES.get(fw.brand, FIREWALL_TEMPLATES["fortigate"])
    found = client.call("template.get", {"output": ["templateid", "host"], "filter": {"host": [template]}}) or []
    if not found:
        raise ZabbixError(
            f'Template "{template}" not found in Zabbix. {FIREWALL_TEMPLATE_HINT.get(fw.brand, "")}'.strip()
        )
    payload = firewall_host_payload(fw, snmp, str(found[0]["templateid"]), _group_id(client, group))
    result = client.call("host.create", payload)
    return str(result["hostids"][0])


def remove_firewall_host(client: ZabbixClient, fw: Firewall) -> bool:
    """Delete Orbit's own SNMP host of this firewall (never a host made by hand). True when one was deleted."""
    own = find_orbit_firewall_host(client, fw)
    if own is None:
        return False
    client.call("host.delete", [str(own["hostid"])])
    return True


# ---- Exchange lines: ping checks per probe IP ----------------------------------------------------
# Primary: Zabbix simple checks on the line's own host (the Zabbix server pings). Fallback when the
# server can't reach the exchange IPs: a PC on the trading LAN runs collectors/linecheck.ps1
# (orbit.linecheck, template "Orbit Line Checker") whose discovery gives numeric items per IP.

LINE_GROUP_DEFAULT = "Orbit/Lines"
LINE_CHECK_DELAY = "30s"
LINE_PING_ARGS = "5,200,,1000"  # 5 packets, 200 ms apart, default size, 1000 ms timeout
LINE_STALE_SECONDS = 180
_LINE_KEY_RE = re.compile(r"^(icmpping|icmppingsec|icmppingloss)\[([^,\]]+)((?:,[^,\]]*)*)\]$")
_LINECHECK_RE = re.compile(r"^orbit\.linecheck\.(ok|ms|max|loss)\[([^\]]+)\]$")
KEY_LINECHECK_PREFIX = "orbit.linecheck."


def line_host_name(line: Line) -> str:
    return f"orbit-line-{line.id}"


def line_item_specs(ip: str) -> list[dict[str, Any]]:
    """The four simple checks of one probe IP (every 30 s)."""
    base = {"type": 3, "delay": LINE_CHECK_DELAY, "history": "31d", "trends": "400d"}
    tags = [{"tag": "orbit", "value": "line"}, {"tag": "probe_ip", "value": ip}]
    return [
        {
            **base,
            "key_": f"icmpping[{ip},{LINE_PING_ARGS}]",
            "name": f"Ping {ip}: reachable",
            "value_type": 3,
            "tags": tags,
        },
        {
            **base,
            "key_": f"icmppingsec[{ip},{LINE_PING_ARGS},avg]",
            "name": f"Ping {ip}: average latency",
            "value_type": 0,
            "units": "s",
            "tags": tags,
        },
        {
            **base,
            "key_": f"icmppingsec[{ip},{LINE_PING_ARGS},max]",
            "name": f"Ping {ip}: highest latency",
            "value_type": 0,
            "units": "s",
            "tags": tags,
        },
        {
            **base,
            "key_": f"icmppingloss[{ip},{LINE_PING_ARGS}]",
            "name": f"Ping {ip}: packet loss",
            "value_type": 0,
            "units": "%",
            "tags": tags,
        },
    ]


def _group_id(client: ZabbixClient, group: str) -> str:
    groups = client.call("hostgroup.get", {"output": ["groupid", "name"], "filter": {"name": [group]}}) or []
    if groups:
        return str(groups[0]["groupid"])
    return str(client.call("hostgroup.create", {"name": group})["groupids"][0])


def ensure_line_host(client: ZabbixClient, line: Line, group: str = LINE_GROUP_DEFAULT) -> str:
    """Create or update the Zabbix host of an exchange line: host "orbit-line-<id>" in `group`, one
    agent-type interface (the first probe IP; only so the simple checks have an interface on every
    Zabbix version) and four simple checks per probe IP. Checks of removed IPs are deleted.
    Returns the host id."""
    ips = list(line.probe_ips or [])
    if not ips:
        raise ZabbixError("The line has no probe IPs to ping.")
    name = line_host_name(line)
    visible = f"Line {line.name}"[:128]
    tags = [
        {"tag": "orbit", "value": "line"},
        {"tag": "member", "value": (line.member or "")[:255]},
        {"tag": "segments", "value": ",".join(exl.segments(line))},
    ]
    hostid = None
    if line.zabbix_host_id:
        found = client.host_get(hostids=[line.zabbix_host_id])
        hostid = str(found[0]["hostid"]) if found else None
    if hostid is None:
        found = client.host_get(filter={"host": [name]})
        hostid = str(found[0]["hostid"]) if found else None
    iface = {"type": 1, "main": 1, "useip": 1, "ip": ips[0], "dns": "", "port": "10050"}
    if hostid is None:
        result = client.call(
            "host.create",
            {
                "host": name,
                "name": visible,
                "groups": [{"groupid": _group_id(client, group)}],
                "tags": tags,
                "interfaces": [iface],
            },
        )
        hostid = str(result["hostids"][0])
    else:
        client.call("host.update", {"hostid": hostid, "name": visible, "tags": tags})
    ifaces = (
        client.call("hostinterface.get", {"output": ["interfaceid", "ip", "main", "type"], "hostids": [hostid]}) or []
    )
    main = next((i for i in ifaces if str(i.get("main")) == "1"), ifaces[0] if ifaces else None)
    if main is not None and str(main.get("ip")) != ips[0]:
        client.call("hostinterface.update", {"interfaceid": main["interfaceid"], "ip": ips[0]})
    wanted = {spec["key_"]: spec for ip in ips for spec in line_item_specs(ip)}
    existing = client.item_get(
        hostids=[hostid], search={"key_": "icmpping"}, startSearch=True, output=["itemid", "key_"]
    )
    have = {str(i["key_"]): str(i["itemid"]) for i in existing}
    create = [
        {**spec, "hostid": hostid, **({"interfaceid": str(main["interfaceid"])} if main is not None else {})}
        for key, spec in wanted.items()
        if key not in have
    ]
    if create:
        client.call("item.create", create)
    stale = [itemid for key, itemid in have.items() if key not in wanted]
    if stale:
        client.call("item.delete", stale)
    return hostid


def remove_line_host(client: ZabbixClient, line: Line) -> bool:
    """Delete the host that ensure_line_host made for this line (only a host named orbit-line-<id>
    with the tag orbit=line; a host linked by hand is left alone). True when a host was deleted."""
    if not line.zabbix_host_id:
        return False
    hosts = client.host_get(hostids=[line.zabbix_host_id], selectTags=["tag", "value"])
    if not hosts:
        return False
    h = hosts[0]
    tagged = any(t.get("tag") == "orbit" and t.get("value") == "line" for t in h.get("tags") or [])
    if str(h.get("host")) != line_host_name(line) or not tagged:
        return False
    client.call("host.delete", [str(h["hostid"])])
    return True


LINE_CHECKER_TEMPLATE = "Orbit Line Checker"
LINE_TARGETS_MACRO = "{$ORBIT.LINE.TARGETS}"


def set_checker_targets(client: ZabbixClient, hostid: str, ips: list[str]) -> None:
    """Point a line-checker PC at its IPs: link the "Orbit Line Checker" template (when there is
    something to ping) and set the host macro {$ORBIT.LINE.TARGETS} = "ip1,ip2". The template's item
    orbit.linecheck["{$ORBIT.LINE.TARGETS}"] passes the list to the collector, so a changed IP reaches
    the PC with the next active-check refresh: no reinstall, no file on the PC."""
    value = ",".join(ips)
    hosts = client.host_get(
        hostids=[hostid], selectParentTemplates=["templateid", "host"], selectMacros=["hostmacroid", "macro", "value"]
    )
    if not hosts:
        raise ZabbixError(f"Zabbix host {hostid} not found.")
    h = hosts[0]
    if ips and not any(str(t.get("host")) == LINE_CHECKER_TEMPLATE for t in h.get("parentTemplates") or []):
        found = client.call(
            "template.get", {"output": ["templateid", "host"], "filter": {"host": [LINE_CHECKER_TEMPLATE]}}
        )
        if not found:
            raise ZabbixError(
                f"Template not found in Zabbix: {LINE_CHECKER_TEMPLATE}. "
                "Import infra/zabbix/orbit-windows-template.yaml first."
            )
        client.call(
            "host.massadd", {"hosts": [{"hostid": hostid}], "templates": [{"templateid": str(found[0]["templateid"])}]}
        )
    macro = next((m for m in h.get("macros") or [] if m.get("macro") == LINE_TARGETS_MACRO), None)
    if macro is None:
        if ips:
            client.call("usermacro.create", {"hostid": hostid, "macro": LINE_TARGETS_MACRO, "value": value})
    elif str(macro.get("value") or "") != value:
        client.call("usermacro.update", {"hostmacroid": str(macro["hostmacroid"]), "value": value})


@dataclass
class ProbeItems:
    """The items of one probe IP from one source: ok / avg / max / loss (any may be missing)."""

    source: str
    items: dict[str, dict[str, Any]]


def index_probe_items(items: Iterable[dict[str, Any]], source: str) -> dict[str, ProbeItems]:
    """IP -> its ping items. Server simple checks (icmpping*[ip,...]) or agent items (orbit.linecheck.*[ip])."""
    out: dict[str, ProbeItems] = {}
    for it in items:
        key = str(it.get("key_") or "")
        m = _LINE_KEY_RE.match(key) if source == "server" else _LINECHECK_RE.match(key)
        if m is None:
            continue
        if source == "server":
            kind, ip, rest = m.group(1), m.group(2).strip(), m.group(3)
            if kind == "icmpping":
                metric = "ok"
            elif kind == "icmppingloss":
                metric = "loss"
            else:
                mode = rest.rsplit(",", 1)[-1].strip() if rest.count(",") >= 5 else "avg"
                metric = "max" if mode == "max" else "avg" if mode in ("avg", "") else ""
            if not metric:
                continue
        else:
            metric = {"ok": "ok", "ms": "avg", "max": "max", "loss": "loss"}[m.group(1)]
            ip = m.group(2).strip()
        out.setdefault(_norm_ip(ip), ProbeItems(source, {})).items[metric] = it
    return out


def _probe_from(ip: str, p: ProbeItems) -> ProbeResult:
    ok_item = p.items["ok"]
    ok = str(ok_item.get("lastvalue")) == "1"
    scale = 1000.0 if p.source == "server" else 1.0  # simple checks report seconds, the agent milliseconds

    def ms(metric: str) -> float | None:
        it = p.items.get(metric)
        v = _float(it.get("lastvalue")) if it is not None else None
        return round(v * scale, 1) if v is not None and ok else None

    loss_item = p.items.get("loss")
    loss = _float(loss_item.get("lastvalue")) if loss_item is not None else None
    return ProbeResult(
        ip=ip,
        ok=ok,
        latency_ms=ms("avg"),
        max_ms=ms("max"),
        loss_pct=round(loss, 1) if loss is not None else (0.0 if ok else 100.0),
        source=p.source,
    )


def map_exchange_probes(
    line: Line,
    server: dict[str, ProbeItems],
    agent: dict[str, ProbeItems],
    now: datetime,
    agent_first: bool = False,
) -> tuple[list[ProbeResult], list[dict[str, Any]]]:
    """One result per probe IP from the line's method first (agent: the checker PC's items; server: the
    Zabbix simple checks), else the other source when it has fresh data, else no data.
    Also returns the "ok" items used (for the market-hours uptime)."""
    results: list[ProbeResult] = []
    ok_items: list[dict[str, Any]] = []
    for ip in line.probe_ips or []:
        chosen = None
        for src in (agent, server) if agent_first else (server, agent):
            p = src.get(_norm_ip(ip))
            if p is not None and "ok" in p.items and _fresh_line(p.items["ok"], now):
                chosen = p
                break
        if chosen is None:
            results.append(ProbeResult(ip=ip))
            continue
        results.append(_probe_from(ip, chosen))
        ok_items.append(chosen.items["ok"])
    return results, ok_items


def _fresh_line(item: dict[str, Any], now: datetime) -> bool:
    clock = _clock(item)
    return clock is not None and (now - clock).total_seconds() <= LINE_STALE_SECONDS


def uptime_today(rows: list[dict[str, Any]], window: tuple[datetime, datetime] | None) -> float | None:
    """Market-hours uptime from the probe IPs' "ok" history: a 30 s slot is up when any IP answered."""
    if window is None:
        return None
    slots: dict[int, float] = {}
    for r in rows:
        v = _float(r.get("value"))
        if v is None:
            continue
        slot = int(r["clock"]) // 30 * 30
        slots[slot] = max(slots.get(slot, 0.0), 1.0 if v >= 1 else 0.0)
    samples = [(datetime.fromtimestamp(s, UTC), v) for s, v in slots.items()]
    return mhours.uptime_from_samples(samples, [window])


def uptime_30d(rows: list[dict[str, Any]], wins: list[tuple[datetime, datetime]]) -> float | None:
    """Market-hours uptime from hourly trends: per hour the best IP's average, weighted by the part of
    the hour that lies inside market hours."""
    hours: dict[int, float] = {}
    for r in rows:
        v = _float(r.get("value_avg"))
        if v is None:
            continue
        c = int(r["clock"])
        hours[c] = max(hours.get(c, 0.0), v)
    return mhours.uptime_from_buckets(((datetime.fromtimestamp(c, UTC), 3600.0, v) for c, v in hours.items()), wins)


def points_from_history(rows: list[dict[str, Any]], scale: float = 1.0) -> Points:
    out: Points = []
    for r in rows:
        v = _float(r.get("value"))
        if v is None:
            continue
        out.append((datetime.fromtimestamp(int(r["clock"]), UTC), v * scale))
    return out


def points_from_trends(rows: list[dict[str, Any]], scale: float = 1.0) -> Points:
    out: Points = []
    for r in sorted(rows, key=lambda x: int(x["clock"])):
        v = _float(r.get("value_avg"))
        if v is None:
            continue
        out.append((datetime.fromtimestamp(int(r["clock"]), UTC), v * scale))
    return out


def _step_seconds(points: Points) -> int:
    """Typical gap between two samples of one item (median), in seconds; 60 when it can't be told."""
    stamps = sorted(int(ts.timestamp()) for ts, _ in points)
    gaps = sorted(b - a for a, b in itertools.pairwise(stamps) if b > a)
    return max(1, gaps[len(gaps) // 2]) if gaps else 60


def sum_series(series: list[Points]) -> Points:
    """Adds the series of several items into one, e.g. the traffic of each network card of a PC.

    Every item is collected at its own offset, so raw timestamps never match. Samples are grouped into buckets
    of the slowest item's step; in each bucket every item counts once (its average there). An item with no
    sample in a bucket uses its nearest sample up to 2 steps away (earlier first), so one late sample doesn't
    dip the sum. Buckets where no item has data are left out, so a real gap stays a gap."""
    items = [s for s in series if s]
    if not items:
        return []
    if len(items) == 1:
        return sorted(items[0])
    step = max(_step_seconds(s) for s in items)
    per_item: list[dict[int, float]] = []
    for s in items:
        acc: dict[int, list[float]] = {}
        for ts, v in s:
            acc.setdefault(int(ts.timestamp()) // step * step, []).append(v)
        per_item.append({b: sum(vs) / len(vs) for b, vs in acc.items()})
    out: Points = []
    for b in sorted(set().union(*per_item)):
        total = 0.0
        for buckets in per_item:
            if b in buckets:
                total += buckets[b]
                continue
            near = next((buckets[n] for n in (b - step, b - 2 * step, b + step, b + 2 * step) if n in buckets), None)
            if near is not None:
                total += near
        out.append((datetime.fromtimestamp(b, UTC), total))
    return out


def _users_now(host_items: dict[str, dict[str, Any]]) -> tuple[set[str], set[str]]:
    """(all user names, user names with a remote client) from orbit.users, else orbit.sessions."""
    users: set[str] = set()
    remote: set[str] = set()
    lu = map_users(host_items[KEY_USERS].get("lastvalue")) if KEY_USERS in host_items else None
    entries: list[Any] = list(lu.users) if lu is not None else []
    if not entries and KEY_SESSIONS in host_items:
        entries = list(map_sessions(host_items[KEY_SESSIONS].get("lastvalue")))
    for u in entries:
        name = (u.username or "").strip().lower()
        if not name:
            continue
        users.add(name)
        if u.client_name:
            remote.add(name)
    return users, remote


def guess_for_host(
    db: Session, device: Device | None, hostname: str, host_items: dict[str, dict[str, Any]], inv: dict[str, Any]
) -> TypeGuess:
    """Type guess for an agent host (rules in app/type_guess.py): OS + chassis from orbit.inventory, the RDP
    role (orbit.sessions item), users now (orbit.users) plus the device's logon history, and whether the
    host name shows up as the client of sessions on Orbit's RDP servers."""
    users, remote = _users_now(host_items)
    if device is not None and device.id is not None:
        rows = db.execute(
            select(LogonEvent.username, LogonEvent.logon_type)
            .where(LogonEvent.device_id == device.id, LogonEvent.event == "logon")
            .distinct()
        ).tuples()
        for name, logon_type in rows:
            users.add(name.strip().lower())
            if logon_type == 10:  # Remote Desktop
                remote.add(name.strip().lower())
    names = {hostname.upper(), hostname.upper()[:15]}
    client_seen = (
        db.scalar(select(RdpSession.id).where(func.upper(RdpSession.client_name).in_(names)).limit(1)) is not None
    )
    family = str((inv.get("os") or {}).get("family") or "")
    desktop = inv.get("os_desktop")
    if family == "linux" and desktop is not True and KEY_USERS in host_items:
        # A graphical session now (X11 / Wayland in orbit.users) shows a desktop too.
        raw = parse_json_value(host_items[KEY_USERS].get("lastvalue"))
        if linux_os.desktop_signal({}, raw.get("users") if isinstance(raw, dict) else None):
            desktop = True
    return guess_device_type(
        os_name=str((inv.get("os") or {}).get("name") or ""),
        product_type=str(inv.get("os_product_type") or ""),
        chassis=str((inv.get("hardware") or {}).get("chassis") or ""),
        rdp_role=KEY_SESSIONS in host_items,
        users_seen=len(users),
        rdp_users=len(remote),
        rdp_client_seen=client_seen,
        os_family=family,
        desktop=desktop if isinstance(desktop, bool) else None,
    )


def _apply_guess(device: Device, guess: TypeGuess, *, set_type: bool) -> None:
    if set_type:
        device.type = guess.type
    device.type_guess = guess.type
    device.type_guess_reason = guess.reason[:160]


# ---- Provider ------------------------------------------------------------------------------


class ZabbixProvider(Provider):
    name = "zabbix"

    def __init__(
        self,
        client: ZabbixClient,
        probe_host: str = "orbit-probe",
        cache_seconds: float = 30.0,
        switch_templates: list[str] | None = None,
        switch_group: str = "Orbit/Switches",
        syslog_dir: str | None = None,
        firewall_api_kwargs: dict[str, Any] | None = None,
        line_group: str = LINE_GROUP_DEFAULT,
        firewall_group: str = FIREWALL_GROUP_DEFAULT,
        firewall_source_ip: str = "",
    ) -> None:
        self.client = client
        self.probe_host = probe_host
        self.cache_seconds = cache_seconds
        self.switch_templates = switch_templates or list(SWITCH_TEMPLATES_DEFAULT)
        self.switch_group = switch_group
        self.line_group = line_group
        self.firewall_group = firewall_group
        # The address firewalls see Orbit's SNMP and API traffic come from (named in the "ask for" hints).
        self.firewall_source = firewall_source_ip or "the Orbit server"
        self.syslog = SyslogThreatCounter(syslog_dir) if syslog_dir else None
        self.firewall_api_kwargs = firewall_api_kwargs or {}  # tests inject transport / cert_fetcher
        self._api_ok: dict[int, float] = {}  # firewall id -> monotonic time of the last good API test
        self._api_err: dict[int, str] = {}  # firewall id -> why the last API test failed (shown on the card)
        self._cache: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self._logons_since: int | None = None  # Zabbix clock of the last logon history pull
        self._logons_pulled = 0.0
        # Request 171 (DESKTOP-FK0LGJE, 29 Oct 2026: its clock was 3 minutes slow, so every fresh value looked 3+ min
        # old and the PC flipped to "monitoring agent missing" every minute): each host's clock offset, learnt from when
        # its ping values arrive here. hostid -> (last ping clock seen, recent offsets in seconds; + = the PC is slow).
        self._clock_offsets: dict[str, tuple[int, list[float]]] = {}

    def _host_now(self, hostid: str, items: dict[str, dict[str, Any]], now: datetime) -> datetime:
        """`now` on this host's clock, for judging how old its values are (they carry the PC's own time). The offset is
        the smallest delay between a new ping value's own time and when Orbit first saw it, over the last
        CLOCK_SAMPLES new values (the smallest, so a late batch never counts as a slow clock), within +-CLOCK_MAX.
        Offsets under CLOCK_MIN are ignored (normal delivery delay)."""
        ping = items.get(KEY_PING)
        clock = _int(ping.get("lastclock")) if ping else None
        with self._lock:
            last, samples = self._clock_offsets.get(hostid, (None, []))
            if clock is not None and clock > 0 and clock != last:
                # Only a value that changed while Orbit watched says how late it came; the first one seen (after a
                # start of the backend) may be old for another reason (the PC went off), so it is only remembered.
                if last is not None:
                    samples = [*samples, now.timestamp() - clock][-CLOCK_SAMPLES:]
                self._clock_offsets[hostid] = (clock, samples)
        if not samples:
            return now
        offset = max(-CLOCK_MAX, min(CLOCK_MAX, min(samples)))
        return now if abs(offset) < CLOCK_MIN else now - timedelta(seconds=offset)

    def clock_offset(self, hostid: str) -> float | None:
        """The learnt clock offset of a host in seconds (+ = slow), or None before its first new ping value."""
        with self._lock:
            _, samples = self._clock_offsets.get(hostid, (None, []))
        return round(min(samples), 1) if samples else None

    def _cached(self, key: str, fn: Any) -> Any:
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.monotonic() - hit[0] < self.cache_seconds:
                return hit[1]
        value = fn()
        with self._lock:
            self._cache[key] = (time.monotonic(), value)
        return value

    def _items(self, hostids: list[str]) -> dict[str, dict[str, dict[str, Any]]]:
        if not hostids:
            return {}
        key = "items:" + ",".join(sorted(hostids))
        return self._cached(  # type: ignore[no-any-return]
            key,
            lambda: index_items(
                self.client.item_get(
                    hostids=hostids,
                    search={"key_": ITEM_SEARCH_PREFIXES},
                    searchByAny=True,
                    startSearch=True,
                    monitored=True,
                )
            ),
        )

    def _problems(self, hostids: list[str]) -> dict[str, list[dict[str, Any]]]:
        if not hostids:
            return {}

        # problem.get does not return host ids, so read the triggers in PROBLEM state with their hosts.
        def load() -> dict[str, list[dict[str, Any]]]:
            triggers = self.client.call(
                "trigger.get",
                {
                    "output": ["triggerid", "priority"],
                    "hostids": hostids,
                    "only_true": True,
                    "monitored": True,
                    "filter": {"value": 1},
                    "selectHosts": ["hostid"],
                    "selectTags": ["tag", "value"],
                },
            )
            out: dict[str, list[dict[str, Any]]] = {}
            for t in triggers or []:
                # The template tags each trigger with scope=...; scope=internet is the "LAN only" trigger.
                scope = next(
                    (
                        str(tg.get("value"))
                        for tg in t.get("tags") or []
                        if isinstance(tg, dict) and tg.get("tag") == "scope"
                    ),
                    None,
                )
                for h in t.get("hosts", []):
                    out.setdefault(str(h["hostid"]), []).append({"severity": t.get("priority", 0), "scope": scope})
            return out

        return self._cached("problems:" + ",".join(sorted(hostids)), load)  # type: ignore[no-any-return]

    def device_live(self, devices: list[Device]) -> dict[int, DeviceLive]:
        now = utcnow()
        hostids = [d.zabbix_host_id for d in devices if d.zabbix_host_id]
        try:
            items = self._items(hostids)
            problems = self._problems(hostids)
        except ZabbixError:
            return {d.id: DeviceLive() for d in devices}
        out: dict[int, DeviceLive] = {}
        for d in devices:
            if not d.zabbix_host_id or d.state == "retired":
                out[d.id] = DeviceLive()
                continue
            host_items = items.get(d.zabbix_host_id, {})
            host_now = self._host_now(d.zabbix_host_id, host_items, now)
            out[d.id] = map_device_live(host_items, host_now, problems.get(d.zabbix_host_id, []))
        return out

    def sessions(self, servers: list[Device]) -> dict[int, list[LiveSession]]:
        hostids = [s.zabbix_host_id for s in servers if s.zabbix_host_id]
        try:
            items = self._items(hostids)
        except ZabbixError:
            return {}
        now = utcnow()
        out: dict[int, list[LiveSession]] = {}
        for s in servers:
            host_items = items.get(s.zabbix_host_id or "", {})
            host_now = self._host_now(s.zabbix_host_id or "", host_items, now)
            # orbit.users (every machine) is preferred; orbit.sessions is the older array-only item.
            users_item = host_items.get(KEY_USERS)
            if _fresh(users_item, host_now) and users_item is not None:
                lu = map_users(users_item.get("lastvalue"))
                if lu is not None:
                    out[s.id] = users_to_sessions(lu)
                    continue
            it = host_items.get(KEY_SESSIONS)
            if it is None or not _fresh(it, host_now):
                continue
            out[s.id] = map_sessions(it.get("lastvalue"))
        return out

    def users(self, devices: list[Device]) -> dict[int, LiveUsers]:
        hostids = [d.zabbix_host_id for d in devices if d.zabbix_host_id]
        try:
            items = self._items(hostids)
        except ZabbixError:
            return {}
        now = utcnow()
        out: dict[int, LiveUsers] = {}
        for d in devices:
            host_items = items.get(d.zabbix_host_id or "", {})
            it = host_items.get(KEY_USERS)
            if (
                d.state == "retired"
                or it is None
                or not _fresh(it, self._host_now(d.zabbix_host_id or "", host_items, now))
            ):
                continue
            lu = map_users(it.get("lastvalue"))
            if lu is not None:
                out[d.id] = lu
        return out

    def logon_events(self, devices: list[Device]) -> dict[int, list[LiveLogon]]:
        """Reads orbit.logons history values since the previous pull (at most every 2 minutes).
        Each value holds only the events that are new since the agent's previous run."""
        if time.monotonic() - self._logons_pulled < LOGON_PULL_SECONDS:
            return {}
        by_host = {d.zabbix_host_id: d.id for d in devices if d.zabbix_host_id}
        if not by_host:
            return {}
        now = int(time.time())
        since = self._logons_since if self._logons_since is not None else now - LOGON_FIRST_LOOKBACK
        try:
            items = self._items(list(by_host))
            item_host: dict[str, str] = {}
            for hid, host_items in items.items():
                it = host_items.get(KEY_LOGONS)
                if it is None:
                    continue
                last = _clock(it)
                if last is not None and int(last.timestamp()) >= since:
                    item_host[str(it["itemid"])] = hid
            rows = self.client.history_get(list(item_host), VALUE_TYPE_TEXT, since, now) if item_host else []
        except ZabbixError:
            return {}
        self._logons_pulled = time.monotonic()
        self._logons_since = now - 60  # small overlap; duplicates are dropped when storing
        out: dict[int, list[LiveLogon]] = {}
        for r in rows:
            hid = item_host.get(str(r.get("itemid")))
            if hid is None:
                continue
            out.setdefault(by_host[hid], []).extend(map_logons(r.get("value")))
        return out

    def _probe_items(self) -> dict[str, dict[str, Any]]:
        def load() -> dict[str, dict[str, Any]]:
            hosts = self.client.host_get(filter={"host": [self.probe_host]})
            if not hosts:
                return {}
            items = self.client.item_get(hostids=[hosts[0]["hostid"]], search={"key_": "icmpping"}, startSearch=True)
            return {str(i["key_"]): i for i in items}

        return self._cached("probe", load)  # type: ignore[no-any-return]

    def _outside_items(self) -> list[dict[str, Any]]:
        """orbit.outside items of whichever host runs the outside checker (found by key, no setting needed)."""
        return self._cached(  # type: ignore[no-any-return]
            "outside", lambda: self.client.item_get(filter={"key_": KEY_OUTSIDE}, monitored=True)
        )

    def line_live(self, lines: list[Line]) -> dict[int, LineLive]:
        exchange = [ln for ln in lines if exl.is_exchange(ln)]
        out_x = self._exchange_live(exchange) if exchange else {}
        lines = [ln for ln in lines if not exl.is_exchange(ln)]
        if not lines:
            return out_x
        return {**self._internet_live(lines), **out_x}

    def _internet_live(self, lines: list[Line]) -> dict[int, LineLive]:
        hostids = [ln.zabbix_host_id for ln in lines if ln.zabbix_host_id]
        try:
            items = self._items(hostids)
            probe = self._probe_items()
            outside = map_outside(self._outside_items(), utcnow())
        except ZabbixError:
            return {ln.id: LineLive() for ln in lines}
        try:
            line_ifaces = self._line_ifaces(lines)
        except ZabbixError:
            line_ifaces = {}
        out: dict[int, LineLive] = {}
        for ln in lines:
            lv = map_line_live(ln, items.get(ln.zabbix_host_id or "", {}), probe, outside)
            ping = items.get(ln.zabbix_host_id or "", {}).get(KEY_ICMP)
            if ping is not None:
                lv.uptime_pct_30d = self._uptime_30d(str(ping["itemid"]))
            out[ln.id] = fwmap.apply_iface_to_line(lv, line_ifaces.get(ln.id))
        return out

    # ---- firewalls (mapping in zabbix_firewall.py) ------------------------------------------

    def _fw_items(self, hostids: list[str]) -> dict[str, fwmap.FirewallItems]:
        """All monitored items of the firewall hosts, with names and tags (the interface tag names the port)."""
        if not hostids:
            return {}

        def load() -> dict[str, fwmap.FirewallItems]:
            rows = self.client.item_get(
                hostids=hostids,
                monitored=True,
                output=["itemid", "hostid", "key_", "name", "lastvalue", "lastclock", "value_type", "units"],
                selectTags=["tag", "value"],
            )
            by_host: dict[str, list[dict[str, Any]]] = {}
            for r in rows:
                by_host.setdefault(str(r.get("hostid")), []).append(r)
            return {h: fwmap.index_firewall_items(v) for h, v in by_host.items()}

        return self._cached("fwitems:" + ",".join(sorted(hostids)), load)  # type: ignore[no-any-return]

    def _fw_hostids(self, firewalls: list[Firewall]) -> dict[int, str]:
        """firewall id -> Zabbix host id. A firewall without a saved host id is matched to the Zabbix host
        whose SNMP interface IP is its mgmt_ip, else whose technical host name equals its Orbit name."""
        out = {f.id: f.zabbix_host_id for f in firewalls if f.zabbix_host_id}
        need = [f for f in firewalls if not f.zabbix_host_id]
        if not need:
            return out

        def load() -> tuple[dict[str, str], dict[str, str]]:
            ips = sorted({f.mgmt_ip for f in need})
            names = sorted({f.name for f in need})
            by_ip: dict[str, str] = {}
            for i in self.client.call(
                "hostinterface.get", {"output": ["hostid", "ip"], "filter": {"ip": ips, "type": 2}}
            ):
                by_ip.setdefault(str(i.get("ip")), str(i.get("hostid")))
            by_name = {
                str(h.get("host")).lower(): str(h["hostid"]) for h in self.client.host_get(filter={"host": names})
            }
            return by_ip, by_name

        key = "fwhosts:" + ",".join(sorted(f"{f.mgmt_ip}/{f.name}" for f in need))
        by_ip, by_name = self._cached(key, load)
        for f in need:
            hid = by_ip.get(f.mgmt_ip) or by_name.get(f.name.lower())
            if hid:
                out[f.id] = hid
        return out

    def _line_ifaces(self, lines: list[Line]) -> dict[int, fwmap.IfaceStats]:
        """line id -> its firewall interface (Line.firewall_port on the firewall's Zabbix host)."""
        line_fw: dict[int, Firewall] = {}
        for ln in lines:
            if not (ln.firewall_id and ln.firewall_port):
                continue
            sess = object_session(ln)
            fw = sess.get(Firewall, ln.firewall_id) if sess is not None else None
            if fw is not None:
                line_fw[ln.id] = fw
        fw_hid = self._fw_hostids(list({f.id: f for f in line_fw.values()}.values())) if line_fw else {}
        fw_host = {lid: fw_hid[f.id] for lid, f in line_fw.items() if f.id in fw_hid}
        if not fw_host:
            return {}
        fw_items = self._fw_items(sorted(set(fw_host.values())))
        out: dict[int, fwmap.IfaceStats] = {}
        for ln in lines:
            hid = fw_host.get(ln.id)
            iface = fw_items[hid].iface(ln.firewall_port) if hid in fw_items else None
            if iface is not None:
                out[ln.id] = iface
        return out

    def _recent_rows(self, fi: fwmap.FirewallItems, key: str | None, seconds: int) -> list[dict[str, Any]]:
        it = fi.by_key.get(key or "")
        if it is None:
            return []
        itemid, vt = str(it["itemid"]), int(it.get("value_type", VALUE_TYPE_FLOAT))

        def load() -> list[dict[str, Any]]:
            now = int(time.time())
            return self.client.history_get([itemid], vt, now - seconds, now)

        return self._cached(f"hist:{itemid}:{seconds}", load)  # type: ignore[no-any-return]

    def _threats_24h(self, fw: Firewall, fi: fwmap.FirewallItems, stats: Any) -> int | None:
        """Syslog count first (both brands); FortiGate falls back to the SNMP blocked-intrusions rate."""
        if stats is not None:
            n = stats.threats_for(fwmap.syslog_ids(fw, fi))
            if n is not None:
                return int(n)
        rate_key = fwmap.keys_for(fw.brand)["threat_rate"]
        if not rate_key or rate_key not in fi.by_key:
            return None
        try:
            return fwmap.integrate_rate(self._recent_rows(fi, rate_key, fwmap.THREATS_WINDOW_SECONDS))
        except ZabbixError:
            return None

    def _uptime_30d(self, itemid: str) -> float | None:
        def load() -> float | None:
            now = int(time.time())
            rows = self.client.trend_get([itemid], now - 30 * 86400, now)
            vals = [_float(r.get("value_avg")) for r in rows]
            nums = [v for v in vals if v is not None]
            return round(sum(nums) / len(nums) * 100, 2) if nums else None

        try:
            return self._cached("uptime:" + itemid, load)  # type: ignore[no-any-return]
        except ZabbixError:
            return None

    def firewall_live(self, firewalls: list[Firewall], lines: list[Line]) -> dict[int, FirewallLive]:
        line_states = self.line_live(lines)
        try:
            fw_hid = self._fw_hostids(firewalls)
            hostids = sorted(set(fw_hid.values()))
            fw_items = self._fw_items(hostids)
            problems = self._problems(hostids)
            hosts = {
                str(h["hostid"]): h
                for h in (
                    self.client.host_get(
                        hostids=hostids, selectInterfaces=["type", "main", "ip", "port", "available", "error"]
                    )
                    if hostids
                    else []
                )
            }
        except ZabbixError:
            down = "Orbit could not read Zabbix just now, so the SNMP state is not known."
            return {f.id: FirewallLive(snmp_error=down if f.snmp_secret else None) for f in firewalls}
        stats = self.syslog.stats() if self.syslog else None
        out: dict[int, FirewallLive] = {}
        for fw in firewalls:
            hid = fw_hid.get(fw.id, "")
            fi = fw_items.get(hid) or fwmap.FirewallItems()
            fw_lines = sorted((x for x in lines if x.firewall_id == fw.id), key=lambda x: x.id)
            wans = [
                fwmap.wan_for_line(n, ln, line_states.get(ln.id, LineLive()), fi) for n, ln in enumerate(fw_lines, 1)
            ]
            keys = fwmap.keys_for(fw.brand)
            rows: dict[str, list[dict[str, Any]]] = {}
            for field_name in ("cpu_pct", "mem_pct"):
                last = _float(fi.value(keys[field_name]))
                # History is only read when the current value is already above the critical line.
                try:
                    rows[field_name] = (
                        self._recent_rows(fi, keys[field_name], fwmap.SUSTAIN_SECONDS)
                        if last is not None and last > fwmap.CRIT_PCT
                        else []
                    )
                except ZabbixError:
                    rows[field_name] = []
            fl = fwmap.map_firewall(
                fw, fi, hosts.get(hid), problems.get(hid, []), wans, rows["cpu_pct"], rows["mem_pct"]
            )
            fl.threats_24h = self._threats_24h(fw, fi, stats)
            ok_at = self._api_ok.get(fw.id)
            fl.api_connected = ok_at is not None and time.monotonic() - ok_at < API_OK_SECONDS
            if not fl.snmp_connected:
                fl.snmp_error = fwmap.snmp_problem(
                    fw, hosts.get(hid), self.firewall_source, snmp_saved=fw.snmp_secret is not None
                )
            if not fl.api_connected and fw.api_token_secret:
                fl.api_error = self._api_err.get(fw.id)
            out[fw.id] = fl
        return out

    def _series(self, hostid: str | None, key_match: Any, range_: str, scale: float = 1.0) -> Points:
        if not hostid:
            return []
        try:
            host_items = self._items([hostid]).get(hostid, {})
            item = next((it for k, it in host_items.items() if key_match(k)), None)
            if item is None:
                return []
            now = int(time.time())
            start = now - RANGE_SECONDS[range_]
            if range_ == "7d":
                return points_from_trends(self.client.trend_get([str(item["itemid"])], start, now), scale)
            vt = int(item.get("value_type", VALUE_TYPE_FLOAT))
            return points_from_history(self.client.history_get([str(item["itemid"])], vt, start, now), scale)
        except ZabbixError:
            return []

    def _summed_series(self, hostid: str | None, prefix: str, range_: str) -> Points:
        """All items whose key starts with `prefix` (one per network card), added up per time bucket: the same
        total as the "now" value (DeviceLive.rx_bps / tx_bps sums every card's last value)."""
        if not hostid:
            return []
        try:
            host_items = self._items([hostid]).get(hostid, {})
        except ZabbixError:
            return []
        items = [it for k, it in sorted(host_items.items()) if k.startswith(prefix)]
        return sum_series(
            [self._item_series(str(it["itemid"]), int(it.get("value_type", VALUE_TYPE_FLOAT)), range_) for it in items]
        )

    def device_metrics(self, device: Device, metric: str, range_: str) -> Points:
        if metric in ("rx", "tx"):
            return self._summed_series(device.zabbix_host_id, KEY_NET_IN if metric == "rx" else KEY_NET_OUT, range_)
        matchers: dict[str, Any] = {
            "cpu": lambda k: k == KEY_CPU,
            "ram": lambda k: k in (KEY_RAM_WIN, KEY_RAM),
            "latency": lambda k: k.startswith(KEY_ICMP_SEC),
        }
        scale = 1000.0 if metric == "latency" else 1.0
        return self._series(device.zabbix_host_id, matchers[metric], range_, scale)

    def line_metrics(self, line: Line, metric: str, range_: str) -> Points:
        if exl.is_exchange(line) and metric in ("latency", "loss"):
            return self._exchange_series(line, metric, range_)
        matchers: dict[str, Any] = {
            "latency": lambda k: k == KEY_ICMP_SEC,
            "loss": lambda k: k == KEY_ICMP_LOSS,
            "rx": lambda k: k.startswith(KEY_NET_IN),
            "tx": lambda k: k.startswith(KEY_NET_OUT),
        }
        if metric in ("rx", "tx"):
            # Traffic of a line comes from its firewall interface when one is mapped.
            try:
                iface = self._line_ifaces([line]).get(line.id)
            except ZabbixError:
                iface = None
            itemid = (iface.rx_itemid if metric == "rx" else iface.tx_itemid) if iface else None
            if itemid:
                return self._item_series(itemid, VALUE_TYPE_FLOAT, range_)
        scale = 1000.0 if metric == "latency" else 1.0
        return self._series(line.zabbix_host_id, matchers[metric], range_, scale)

    def _exchange_series(self, line: Line, metric: str, range_: str) -> Points:
        """Latency / loss chart of an exchange line: its first probe IP that has data (server or agent)."""
        try:
            server, agent = self._exchange_items([line])
        except ZabbixError:
            return []
        want = "avg" if metric == "latency" else "loss"
        srv, agt = server.get(line.zabbix_host_id or "", {}), self._agent_for(line, agent)
        for ip in line.probe_ips or []:
            for src in (agt, srv) if exl.check_method(line) == "agent" else (srv, agt):
                p = src.get(_norm_ip(ip))
                it = p.items.get(want) if p is not None else None
                if it is None or p is None:
                    continue
                points = self._item_series(str(it["itemid"]), int(it.get("value_type", VALUE_TYPE_FLOAT)), range_)
                scale = 1000.0 if metric == "latency" and p.source == "server" else 1.0
                return [(ts, v * scale) for ts, v in points]
        return []

    def _linecheck_items(self) -> list[dict[str, Any]]:
        """orbit.linecheck.*[ip] items of any line-checker PC (found by key, no setting needed)."""
        return self._cached(  # type: ignore[no-any-return]
            "linecheck",
            lambda: self.client.item_get(search={"key_": KEY_LINECHECK_PREFIX}, startSearch=True, monitored=True),
        )

    def _exchange_items(self, lines: list[Line]) -> tuple[dict[str, dict[str, ProbeItems]], dict[str, ProbeItems]]:
        """(line host id -> IP -> server items, IP -> agent items). Agent items of a line's own checker
        device come first; with several checker PCs otherwise the freshest value per IP wins."""
        hostids = [ln.zabbix_host_id for ln in lines if ln.zabbix_host_id]
        items = self._items(hostids)
        server = {hid: index_probe_items(items.get(hid, {}).values(), "server") for hid in hostids}
        rows = sorted(self._linecheck_items(), key=lambda it: int(it.get("lastclock") or 0))
        return server, index_probe_items(rows, "agent")

    def _agent_for(self, line: Line, agent_any: dict[str, ProbeItems]) -> dict[str, ProbeItems]:
        """The line checker's own items when its device is known in Zabbix, else any checker's."""
        dev = line.check_device if exl.check_method(line) == "agent" else None
        hid = dev.zabbix_host_id if dev is not None else None
        if not hid:
            return agent_any
        try:
            rows = [it for it in self._linecheck_items() if str(it.get("hostid")) == hid]
        except ZabbixError:
            return agent_any
        own = index_probe_items(rows, "agent")
        return {**agent_any, **own}

    def _exchange_live(self, lines: list[Line]) -> dict[int, LineLive]:
        now = utcnow()
        try:
            server, agent = self._exchange_items(lines)
        except ZabbixError:
            return {ln.id: LineLive() for ln in lines}
        out: dict[int, LineLive] = {}
        for ln in lines:
            probes, ok_items = map_exchange_probes(
                ln,
                server.get(ln.zabbix_host_id or "", {}),
                self._agent_for(ln, agent),
                now,
                agent_first=exl.check_method(ln) == "agent",
            )
            state, latency, loss = exl.line_state(probes, exl.threshold_ms(ln))
            lv = LineLive(state=state, latency_ms=latency, loss_pct=loss, probe_checks=probes)
            if ok_items:
                lv.market_uptime_today_pct, lv.market_uptime_30d_pct = self._market_uptime(ln, ok_items, now)
            out[ln.id] = lv
        return out

    def _market_uptime(
        self, line: Line, ok_items: list[dict[str, Any]], now: datetime
    ) -> tuple[float | None, float | None]:
        mh = exl.market(line)
        itemids = sorted(str(i["itemid"]) for i in ok_items)
        vt = int(ok_items[0].get("value_type", VALUE_TYPE_UINT))
        key = f"{','.join(itemids)}:{mh.start}-{mh.end}/{mh.winter_end}:{mh.days}"
        today_win = mhours.today_window(mh, now)

        def load_today() -> float | None:
            if today_win is None:
                return None
            rows = self.client.history_get(itemids, vt, int(today_win[0].timestamp()), int(today_win[1].timestamp()))
            return uptime_today(rows, today_win)

        def load_30d() -> float | None:
            start = now - timedelta(days=30)
            wins = mhours.windows(mh, start, now)
            if not wins:
                return None
            return uptime_30d(self.client.trend_get(itemids, int(start.timestamp()), int(now.timestamp())), wins)

        try:
            today = self._cached(f"xup-today:{key}:{today_win[0].date() if today_win else ''}", load_today)
            month = self._cached(f"xup-30d:{key}", load_30d)
        except ZabbixError:
            return None, None
        return today, month

    def _item_series(self, itemid: str, value_type: int, range_: str) -> Points:
        try:
            now = int(time.time())
            start = now - RANGE_SECONDS[range_]
            if range_ == "7d":
                return points_from_trends(self.client.trend_get([itemid], start, now))
            return points_from_history(self.client.history_get([itemid], value_type, start, now))
        except ZabbixError:
            return []

    def switch_live(self, switches: list[Device], known: list[Device]) -> dict[int, SwitchLive]:
        hostids = [s.zabbix_host_id for s in switches if s.zabbix_host_id]
        try:
            items = self._items(hostids)
        except ZabbixError:
            return {}
        now = utcnow()
        out: dict[int, SwitchLive] = {}
        for s in switches:
            if not s.zabbix_host_id:
                continue
            live = map_switch_live(items.get(s.zabbix_host_id, {}), now)
            if live is not None:
                out[s.id] = live
        return out

    def link_switch(self, hostname: str, ip: str, snmp: dict[str, Any] | None) -> str | None:
        return ensure_switch_host(self.client, hostname, ip, snmp, self.switch_templates, self.switch_group)

    def link_line(self, line: Line) -> str | None:
        hostid = ensure_line_host(self.client, line, self.line_group)
        with self._lock:
            self._cache.clear()  # new items: don't serve the old item list for up to cache_seconds
        return hostid

    def unlink_line(self, line: Line) -> None:
        remove_line_host(self.client, line)

    def set_line_checker(self, device: Device, ips: list[str]) -> None:
        if not device.zabbix_host_id:
            if ips:
                raise ZabbixError(
                    f"{device.hostname} has no Zabbix host yet: "
                    "install the Orbit agent on it and wait for it to register."
                )
            return
        set_checker_targets(self.client, device.zabbix_host_id, ips)
        with self._lock:
            self._cache.clear()

    def link_firewall(self, firewall: Firewall, snmp: dict[str, Any]) -> str | None:
        hostid = ensure_firewall_host(self.client, firewall, snmp, self.firewall_group)
        with self._lock:
            self._cache.clear()  # the host lookup by IP / name is cached
        return hostid

    def unlink_firewall(self, firewall: Firewall) -> bool:
        removed = remove_firewall_host(self.client, firewall)
        with self._lock:
            self._cache.clear()
        return removed

    def _hand_made_firewall_host(self, fw: Firewall) -> dict[str, Any] | None:
        """A Zabbix host made by hand for this firewall: SNMP interface IP = mgmt_ip, else host name = its name."""
        rows = self.client.call(
            "hostinterface.get", {"output": ["hostid", "ip"], "filter": {"ip": [fw.mgmt_ip], "type": 2}}
        )
        hostids = [str(r["hostid"]) for r in rows or []]
        params: dict[str, Any] = {"output": FIREWALL_HOST_OUTPUT, "selectInterfaces": FIREWALL_IFACE_OUTPUT}
        hosts = self.client.host_get(hostids=hostids[:1], **params) if hostids else []
        if not hosts:
            hosts = self.client.host_get(filter={"host": [fw.name]}, **params)
        return hosts[0] if hosts else None

    def _test_snmp(self, fw: Firewall, snmp: dict[str, Any] | None) -> tuple[bool, str, str | None]:
        """(ok, one line, id of Orbit's host when the firewall's saved host id should change)."""
        user = str((snmp or {}).get("security_name") or "").strip() or None
        try:
            own = find_orbit_firewall_host(self.client, fw)
            host = own or self._hand_made_firewall_host(fw)
            if host is None:
                if not snmp:
                    return False, "SNMP is not set up: enter the firewall's SNMPv3 user and passwords in Edit.", None
                if not fwsnmp.usable(snmp):
                    return False, "The saved SNMP settings have no SNMPv3 username: enter it in Edit.", None
                hostid = self.link_firewall(fw, snmp)
                template = FIREWALL_TEMPLATES.get(fw.brand, FIREWALL_TEMPLATES["fortigate"])
                return (
                    False,
                    f'Orbit added this firewall to Zabbix (host {firewall_host_name(fw)}, template "{template}") with '
                    "the saved SNMPv3 settings. Zabbix polls it within a minute: click Test again then.",
                    hostid,
                )
        except ZabbixError as exc:
            return False, f"Could not check SNMP in Zabbix: {exc}", None
        own_id = str(own["hostid"]) if own is not None else None
        relink = own_id if own_id and own_id != fw.zabbix_host_id else None
        problem = fwmap.snmp_problem(fw, host, self.firewall_source, snmp_saved=True, user=user)
        if problem is None:
            return True, "SNMP OK.", relink
        if own is None:
            name = str(host.get("name") or host.get("host") or "")
            problem += f' (Zabbix host "{name}" was made by hand: change its SNMP settings in Zabbix, not in Orbit.)'
        return False, problem, relink

    def test_firewall(
        self, firewall: Firewall, snmp: dict[str, Any] | None, api: ApiCredentials | None
    ) -> FirewallTest:
        snmp_ok, snmp_line, relink = self._test_snmp(firewall, snmp)
        firmware = model = None
        api_ok = False
        if api is None or not api.secret:
            api_line = "API not set up (optional: SNMP alone gives the stats)."
            self._api_err.pop(firewall.id, None)
        else:
            kwargs: dict[str, Any] = {"source_ip": self.firewall_source, **self.firewall_api_kwargs}
            result = probe_api(firewall.brand, firewall.mgmt_ip, api, **kwargs)
            api_ok, firmware, model, api_line = result.ok, result.firmware, result.model, result.message
            if api_ok:
                self._api_ok[firewall.id] = time.monotonic()
                self._api_err.pop(firewall.id, None)
            else:
                self._api_ok.pop(firewall.id, None)
                self._api_err[firewall.id] = result.message
        return FirewallTest(
            snmp_ok=snmp_ok,
            api_ok=api_ok,
            message=f"{snmp_line} {api_line}",
            firmware=firmware,
            model=model,
            snmp_message=snmp_line,
            api_message=api_line,
            linked_host_id=relink,
        )

    def firewall_panel(self, firewall: Firewall, api: ApiCredentials) -> dict[str, Any]:
        """Request 53: the panel through the same source address and test hooks as the connection test."""
        from ..firewalls import read_panel

        kwargs: dict[str, Any] = {"source_ip": self.firewall_source, **self.firewall_api_kwargs}
        return read_panel(firewall.brand, firewall.mgmt_ip, api, **kwargs)


# ---- Host sync ------------------------------------------------------------------------------


@dataclass
class SyncResult:
    created: int = 0
    updated: int = 0
    networks_created: int = 0
    revived: int = 0
    conflicts: int = 0  # hosts that claim an existing device's key and were not linked (device_identity.py)
    leftovers_retired: int = 0  # Pending devices made from a host a PC left behind (device_identity.retire_leftover)


# A retired device whose agent was quiet this long and then reports again comes back to Pending.
REVIVE_AFTER_QUIET = timedelta(minutes=5)


def _may_follow(
    device: Device, old_seen: datetime | None, old_listed: bool, now: datetime, *, own_name: bool = False
) -> bool:
    """A pending device follows a new Zabbix host with its key only when the old host has been silent for
    30+ minutes (a reinstall under a new name). Approved devices never move by themselves. A retired one follows
    only a host with its own unique name ("<name>-<suffix>", PC Helper 0.7+) under the same rule, and then comes back
    to Pending like any retired device that reports again (O75 #7: reinstalled with 0.7.x)."""
    if device.state == "retired" and not own_name:
        return False
    if device.state not in ("pending", "retired"):
        return False
    if not old_listed or old_seen is None:
        return True
    return now - old_seen >= identity.FOLLOW_AFTER_SILENT


def _set_aside_leftover(
    db: Session, client: ZabbixClient, h: dict[str, Any], owner: Device, seen: datetime | None, now: datetime
) -> None:
    """A Zabbix host the device `owner` left behind when its name moved to its unique host (request 122): written down
    as left behind, and switched off in Zabbix (status 1, never deleted) once it has sent nothing for an hour, with an
    audit entry. Until then, and if Zabbix refuses, it is only skipped (no device is made from it)."""
    from ..models import AuditLog
    from ..timeutil import as_utc

    hid = str(h["hostid"])
    name = str(h.get("host") or h.get("name") or "")[:128]
    claim = identity.mark_left_behind(db, owner, hid, name, now)
    if str(h.get("status") or "0") == "1":
        return  # already switched off
    quiet_since = seen or (as_utc(claim.first_seen_at) if claim.first_seen_at else now)
    if now - quiet_since < identity.LEFTOVER_DISABLE_AFTER:
        return
    try:
        client.call("host.update", {"hostid": hid, "status": 1})
    except (ZabbixError, httpx.HTTPError) as exc:
        log.warning("could not switch off the left-behind Zabbix host %s (%s): %s", name, hid, exc)
        return
    h["status"] = "1"
    db.add(
        AuditLog(
            user_id=None,
            username=identity.LEFTOVER_BY,
            action="zabbix.host_disable",
            target_type="device",
            target_id=owner.id,
            detail={
                "hostname": owner.hostname,
                "zabbix_host_id": hid,
                "host_name": name,
                "reason": f"left behind by {owner.hostname} after its Zabbix name moved to its own host; "
                "no data for 1 hour",
                "last_data_at": seen.isoformat() if seen else None,
            },
        )
    )
    log.info("switched off the left-behind Zabbix host %s (%s) of %s: no data for 1 hour", name, hid, owner.hostname)


def sync_hosts(db: Session, client: ZabbixClient, *, commit: bool = True) -> SyncResult:
    """Upsert Zabbix hosts that run the Orbit agent into Orbit devices.
    New hosts land as 'pending'. Identity is the BIOS serial from orbit.inventory, else the host name.
    A second host that reports the key of a device bound to another host is never linked automatically
    (security review D1, see device_identity.py). A pending device gets what Orbit Setup sent for it once
    (app/setup.py: alias, user, department, asset tag, notes, consent; the room stays a request)."""
    from .. import access_history
    from ..os_family import settle as settle_os_family
    from ..setup import apply_pending as apply_setup_enrollment
    from ..setup import find_enrollment as find_setup_enrollment

    result = SyncResult()
    # The Orbit OS template of each host ("Orbit Windows" / "Orbit Linux", linked at auto-registration from the
    # agent's HostMetadata) confirms or refuses a change of OS family (app/os_family.py, security review C10).
    hosts = client.host_get(selectParentTemplates=["host"])
    if not hosts:
        return result
    host_templates = {
        str(h["hostid"]): [str(t.get("host") or "") for t in h.get("parentTemplates") or [] if isinstance(t, dict)]
        for h in hosts
    }
    hostids = [str(h["hostid"]) for h in hosts]
    items = index_items(
        client.item_get(hostids=hostids, search={"key_": ["orbit.", "agent.ping"]}, searchByAny=True, startSearch=True)
    )
    linked = {x for x in db.scalars(select(Line.zabbix_host_id)).all() if x} | {
        x for x in db.scalars(select(Firewall.zabbix_host_id)).all() if x
    }
    host_names = {str(h["hostid"]): str(h.get("host") or h.get("name"))[:128] for h in hosts}
    host_seen = {hid: _clock(it[KEY_PING]) if KEY_PING in it else None for hid, it in items.items()}
    now = utcnow()
    for h in hosts:
        hid = str(h["hostid"])
        host_items = items.get(hid, {})
        # Only hosts with the Orbit Windows or Orbit Linux template (orbit.* items exist as soon as the
        # template is linked, before any value arrives). Skipped: lines, firewalls, switches, the probe, and
        # the Orbit VM itself (Zabbix's own Linux template: agent.ping but no orbit.* items).
        if hid in linked or not any(k.startswith("orbit.") for k in host_items):
            continue
        inv = map_inventory(host_items)
        host_name = str(h.get("host") or h.get("name"))[:128]
        device_key = (inv.get("device_key") or f"ZABBIX-{host_name}")[:128]
        device = db.scalar(select(Device).where(Device.device_key == device_key))
        key_arrived = False
        history_event: str | None = None  # the access history row this sighting adds (app/access_history.py)
        if device is None:
            device = db.scalar(select(Device).where(Device.zabbix_host_id == hid))
            changed = (
                identity.changed_key_match(db, inv, exclude_id=device.id)
                if device is not None
                and device.state == "pending"
                and device.device_key.startswith("ZABBIX-")
                and inv.get("device_key")
                else None
            )
            if device is not None and changed is not None:
                # O75 #8: the key that arrived shows this placeholder is an approved PC whose key changed: it leaves
                # Pending (audited) and lets the host go; the approved device gets the claim (below, device is None).
                identity.retire_changed_key(db, device, changed[0], changed[1], now)
                device.zabbix_host_id = None
                device = None
            elif device is not None and device.device_key.startswith("ZABBIX-") and inv.get("device_key"):
                device.device_key = device_key  # inventory arrived after the first sync
                key_arrived = True
                # Its first request (it had no real key at the first sighting), also when an admin approved it early.
                if find_setup_enrollment(db, device_key) is None and not access_history.has_request(db, device.id):
                    history_event = "requested"
            elif device is not None and identity.other_hardware(device, inv.get("device_key")):
                # Another PC reports through this device's own host (the same Windows name: a copied disk image, or
                # new hardware). Lab bug L10: the serial and data flipped between the two PCs. Never merged: a retired
                # device lets the host go (the other PC lands on Pending); otherwise a claim for the admin.
                if device.state == "retired":
                    device.zabbix_host_id = None
                    device = None
                else:
                    ping = host_items.get(KEY_PING)
                    identity.record_other_hardware(db, device, hid, host_name, inv, _clock(ping) if ping else None)
                    result.conflicts += 1
                    continue
        if (
            device is not None
            and device.state in ("pending", "retired")
            and device.discovered_by == "agent"
            and device.device_key.startswith("ZABBIX-")
            and not inv.get("device_key")
        ):
            # Live 23 Oct 2026: a Pending device made from the old plain-named host of a PC whose monitoring moved to
            # its unique host. It goes by itself (audited), and the host is set aside.
            owner = identity.leftover_owner(db, hid, host_name, host_names)
            if owner is not None and owner.id != device.id:
                if device.state == "pending":
                    identity.retire_leftover(db, device, owner, host_names.get(str(owner.zabbix_host_id)), now)
                    result.leftovers_retired += 1
                _set_aside_leftover(db, client, h, owner, host_seen.get(hid), now)
                continue
        if device is None:
            owner = identity.leftover_owner(db, hid, host_name, host_names) if not inv.get("device_key") else None
            if owner is not None:
                # The old plain-named host of a PC that moved to its unique host (no data, so no key): no new device.
                _set_aside_leftover(db, client, h, owner, host_seen.get(hid), now)
                continue
            if identity.left_behind_host(db, hid):
                # A host a device moved away from (request 122) or an admin set aside: no new device from it.
                continue
            if not inv.get("device_key"):
                from ..agent_details import pushed_twin

                if pushed_twin(db, host_name):
                    # Its details came by push (app/agent_details.py): no second, "ZABBIX-<name>" device for the same
                    # PC. The host is bound to it once the host's own inventory names its key (never by the name alone).
                    continue
            changed = identity.changed_key_match(db, inv) if inv.get("device_key") else None
            if changed is not None:
                # O75 #8: an approved PC whose device key changed (its MAC or real BIOS serial): a claim, not a silent
                # second device on Pending.
                ping = host_items.get(KEY_PING)
                identity.record_changed_key(
                    db, changed[0], hid, host_name, inv, _clock(ping) if ping else None, changed[1]
                )
                result.conflicts += 1
                continue
            guess = guess_for_host(db, None, host_name, host_items, inv)
            device = Device(
                device_key=device_key,
                serial=inv.get("serial") or device_key,
                hostname=identity.plain_name(host_name, device_key),  # request 122: without "-<suffix>"
                type=guess.type,
                state="pending",
                discovered_by="agent",
            )
            _apply_guess(device, guess, set_type=True)
            db.add(device)
            db.flush()
            db.add(
                Event(
                    severity="info",
                    kind="new_device",
                    title=f"New device waiting for approval: {device.hostname}",
                    device_id=device.id,
                )
            )
            result.created += 1
            # Its first request to join, unless Orbit Setup sent one (Setup's enroll wrote that row). Without its real
            # key yet (the inventory comes a few minutes later), it is decided when the key arrives.
            if inv.get("device_key") and find_setup_enrollment(db, device_key) is None:
                history_event = "requested"
        else:
            if identity.split_holds(device, hid):
                # "These are 2 different PCs": this PC still reports through the host it shares with the other one;
                # it gets bound once it reports through its own host (PC Helper with unique names, request 122).
                continue
            bound = device.zabbix_host_id
            # Request 122: the PC moved to its unique Zabbix name ("<name>-<suffix>") and its updater vouched for it.
            unique = (
                identity.unique_move(
                    db,
                    device,
                    host_name,
                    host_names.get(bound),
                    now,
                    host_id=hid,
                    seen=host_seen.get(hid),
                    bound_seen=host_seen.get(bound),
                )
                if bound and bound != hid
                else None
            )
            if unique == "skip":
                # Its old plain-named host: nothing to claim, the device lives on its unique host now. Switched off in
                # Zabbix once it has been quiet for an hour.
                if identity.leftover_owner(db, hid, host_name, host_names) is device:
                    _set_aside_leftover(db, client, h, device, host_seen.get(hid), now)
                continue
            if unique == "move":
                identity.record_unique_move(db, device, host_names.get(bound), host_name, old_host_id=bound)
            elif (
                bound
                and bound != hid
                and not _may_follow(
                    device,
                    host_seen.get(bound),
                    bound in host_names,
                    now,
                    own_name=identity.has_suffix(host_name, device.device_key),
                )
            ):
                # Another host claims this device (a copied key, or a real rename / reinstall): link nothing and
                # copy nothing. Its facts are kept for the admin, with one event per device and host.
                ping = host_items.get(KEY_PING)
                identity.record_host_claim(
                    db, device, hid, host_name, host_names.get(bound), inv, _clock(ping) if ping else None
                )
                result.conflicts += 1
                continue
            result.updated += 1
            # Guess only while the device is still pending, and only while its type is still Orbit's own
            # guess (not one the admin picked). After approval the admin's type is final: e.g. a shared PC
            # with several RDP users reports sessions too, but it isn't an RDP server.
            if device.state == "pending" and device.discovered_by != "scan":
                guess = guess_for_host(db, device, host_name, host_items, inv)
                own = device.type in ("pc", "unknown") or device.type == device.type_guess
                _apply_guess(device, guess, set_type=own)
        newly_bound = device.zabbix_host_id != hid
        device.zabbix_host_id = hid
        if newly_bound and inv.get("device_key"):
            from ..agent_details import drop_placeholders

            # A PC whose details came by push: its host's own inventory proved the key, so the host's "ZABBIX-<name>"
            # placeholder (made before that inventory) is the same PC and goes (app/agent_details.py).
            drop_placeholders(db, device, hid)
        if device.discovered_by == "scan":
            device.discovered_by = "agent"
            guess = guess_for_host(db, device, host_name, host_items, inv)
            _apply_guess(device, guess, set_type=device.type == "unknown")
        # A forged orbit.inventory must not turn a Windows PC into a Linux one (its restrictions would go off): an
        # unconfirmed change of OS family is not applied, only kept as a claim for an admin (C10).
        settle_os_family(db, device, inv, hid, host_name, host_templates.get(hid))
        if "hardware" in inv and device.state != "pending":
            try:  # hardware change events (RAM or a disk removed...); a failure here must not stop the sync
                with db.begin_nested():
                    hw_change.record_changes(db, device, device.hardware, inv["hardware"], now)
            except Exception:
                log.exception("hardware change check failed for %s", host_name)
        for field_name in (
            "serial",
            "hardware",
            "os",
            "ips",
            "software",
            "open_ports",
            "security",
            "agent_version",
        ):
            if field_name in inv:
                setattr(device, field_name, inv[field_name])
        # The MeshCentral link is set only while empty; a different one waits for an admin (remote control
        # must never follow a changed id silently). A node id another device already has (a copied PC whose Mesh
        # agent was not renewed yet) is never linked by itself either. The one exception (T7): the PC's own updater
        # vouched for the same node with its update identity (device_identity.auto_relink); a Zabbix report alone
        # (which a device on the LAN could forge through this host) never re-links.
        mesh = inv.get("mesh_node_id")
        if mesh and not device.mesh_node_id:
            owner = identity.mesh_owner(db, mesh, device.id)
            if owner is None:
                identity.take_node(db, device, mesh)
            else:
                identity.record_mesh_claim(db, device, mesh, hid, host_name, copied_of=owner.alias or owner.hostname)
        elif mesh and mesh != device.mesh_node_id:
            copied = bool(inv.get("copied_from"))
            renewed = bool((inv.get("hardware") or {}).get("identity_renewed"))
            source = f"the PC's updater (also reported by {host_name})"
            if not identity.auto_relink(db, device, mesh, source, copied=copied and not renewed):
                identity.record_mesh_claim(db, device, mesh, hid, host_name, copied=copied)
        if inv.get("ips"):
            # IPs keep following the bound host (DHCP); a new address of an "Open RDP" target is an event.
            new_ip = primary_ip_from(inv["ips"]) or device.primary_ip
            identity.primary_ip_event(db, device, device.primary_ip, new_ip)
            device.primary_ip = new_ip
        ping = host_items.get(KEY_PING)
        seen = _clock(ping) if ping else None
        # A retired device comes back to Pending when its agent was quiet and reports again (agent
        # reinstalled, PC switched on again). One retired while its agent keeps reporting stays retired
        # until then; uninstall the agent to remove a PC for good.
        if (
            device.state == "retired"
            and seen is not None
            and device.last_seen_at is not None
            and seen - device.last_seen_at >= REVIVE_AFTER_QUIET
        ):
            device.state = "pending"
            device.retired_at = None
            device.room_id = None
            device.approved_at = None
            db.add(
                Event(
                    severity="info",
                    kind="new_device",
                    title=f"Retired device is reporting again, waiting for approval: {device.hostname}"[:255],
                    device_id=device.id,
                )
            )
            result.revived += 1
            history_event = "rejoined"
        if history_event is not None:
            access_history.record(
                db,
                history_event,
                device=device,
                agent_version=device.agent_version,
                source_ip=device.primary_ip,
                actor=access_history.AGENT_ACTOR,
                note="Back on Pending: its agent reports again" if history_event == "rejoined" else None,
                # A request decided when the real key arrived dates from the first sighting.
                at=device.created_at if key_arrived and history_event == "requested" else None,
            )
        # Once per enrollment (an admin's later edit is kept). An approved device gets it once, when its real key
        # arrives after it was approved early (lab bug L9): the consent and the details it has none of.
        if device.state == "pending" or (key_arrived and device.state == "approved"):
            apply_setup_enrollment(db, device)
        if seen and (device.last_seen_at is None or seen > device.last_seen_at):
            device.last_seen_at = seen
    db.flush()
    # Request 122 follow-up: a "two agents" claim about the host the device now uses (raised just before its
    # unique-name move) closes by itself.
    identity.settle_own_host_claims(db, now)
    identity.settle_own_mesh_claims(db, now)  # O75 #9
    # A Pending placeholder on the host an approved device now uses ("Use the new agent", 24 Oct 2026) goes.
    result.leftovers_retired += identity.settle_host_placeholders(db)
    # Every subnet the agents report gets a row on the Networks page (never overwrites admin edits).
    result.networks_created = ensure_agent_networks(db)
    if commit:  # commit=False: a pushed PC's details (app/agent_details.py), committed by the caller
        db.commit()
    return result


def primary_ip_from(ips: list[dict[str, Any]]) -> str | None:
    """The agent sorts IPv4 entries with a gateway first, so item 0 is the primary IP."""
    for i in ips:
        if isinstance(i, dict) and i.get("ip"):
            return str(i["ip"])
    return None


# ---- Network discovery (drule / dhost / dservice) --------------------------------------------

DSERVICE_ICMP = 12  # Zabbix discovery check type "ICMP ping"
DSTATUS_UP = "0"


@dataclass
class ZabbixDiscoveredHost:
    ip: str
    dns: str = ""
    ports: set[int] | None = None
    icmp: bool = False
    rule: str = ""
    last_up: datetime | None = None


def map_discovery(rules: list[dict[str, Any]], dhosts: list[dict[str, Any]]) -> list[ZabbixDiscoveredHost]:
    """Up hosts from Zabbix network discovery. One entry per IP; ports from the up TCP-type services."""
    names = {str(r.get("druleid")): str(r.get("name") or "") for r in rules}
    out: dict[str, ZabbixDiscoveredHost] = {}
    for h in dhosts:
        if str(h.get("status")) != DSTATUS_UP:
            continue
        for s in h.get("dservices") or []:
            if not isinstance(s, dict) or str(s.get("status")) != DSTATUS_UP or not s.get("ip"):
                continue
            ip = str(s["ip"])
            found = out.setdefault(
                ip, ZabbixDiscoveredHost(ip=ip, ports=set(), rule=names.get(str(h.get("druleid")), ""))
            )
            if s.get("dns") and not found.dns:
                found.dns = str(s["dns"])
            try:
                stype, port = int(s.get("type") or 0), int(s.get("port") or 0)
            except (TypeError, ValueError):
                continue
            if stype == DSERVICE_ICMP:
                found.icmp = True
            elif port > 0 and found.ports is not None:
                found.ports.add(port)
            seen = _clock({"lastclock": s.get("lastup")})
            if seen and (found.last_up is None or seen > found.last_up):
                found.last_up = seen
    return list(out.values())


def read_discovery(client: ZabbixClient) -> list[ZabbixDiscoveredHost]:
    """Read enabled discovery rules and their discovered hosts/services. Empty when no rule exists."""
    rules = client.call("drule.get", {"output": ["druleid", "name", "iprange", "status"], "filter": {"status": 0}})
    if not rules:
        return []
    dhosts = client.call(
        "dhost.get",
        {
            "output": ["dhostid", "druleid", "status", "lastup"],
            "druleids": [str(r["druleid"]) for r in rules],
            "selectDServices": ["ip", "dns", "port", "type", "status", "lastup"],
        },
    )
    return map_discovery(list(rules), list(dhosts or []))
