"""Zabbix 7.0 provider: JSON-RPC client, item-key mapping and host sync into Orbit devices."""

from __future__ import annotations

import ipaddress
import itertools
import json
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Device, Event, Firewall, Line
from ..timeutil import parse_ts, utcnow
from .base import (
    RANGE_SECONDS,
    DeviceLive,
    FirewallLive,
    FirewallTest,
    LineLive,
    LiveLogon,
    LiveProcess,
    LiveSession,
    Points,
    Provider,
    StaticIpCheck,
    WanLive,
    tcp_reachable,
)

# ---- Item keys --------------------------------------------------------------------

KEY_PING = "agent.ping"
KEY_UPTIME = "system.uptime"
KEY_CPU = "system.cpu.util"
KEY_RAM = "vm.memory.util"
KEY_NET_IN = "net.if.in["
KEY_NET_OUT = "net.if.out["
KEY_INVENTORY = "orbit.inventory"
KEY_IPS = "orbit.ips"
KEY_SOFTWARE = "orbit.software"
KEY_PORTS = "orbit.ports"
KEY_INTERNET = "orbit.internet"
KEY_IDLE = "orbit.idle"
KEY_SESSIONS = "orbit.sessions"
KEY_SECURITY = "orbit.security"
KEY_LOGONS = "orbit.logons"
# Outside view of the static IPs from the branch-PC outside checker (template "Orbit Outside Checker").
KEY_OUTSIDE = "orbit.outside"
OUTSIDE_STALE_SECONDS = 600
VALUE_TYPE_TEXT = 4
LOGON_FIRST_LOOKBACK = 24 * 3600  # first pull after a backend start (Zabbix keeps 7 days)
LOGON_PULL_SECONDS = 120
LOGON_EVENT_KINDS = {"logon", "logoff", "failed", "lock", "unlock"}
# Simple checks on a line host (inside view) and on the probe host (outside view, per static IP).
KEY_ICMP = "icmpping"
KEY_ICMP_SEC = "icmppingsec"
KEY_ICMP_LOSS = "icmppingloss"

ITEM_SEARCH_PREFIXES = ["agent.ping", "system.", "vm.memory", "net.if.", "orbit.", "icmpping", "vpn.", "fw."]
AGENT_STALE_SECONDS = 180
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
    ping = items.get(KEY_PING)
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
    ram = items.get(KEY_RAM)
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

    live.health = health_from_problems(problems or [])
    if live.health == "ok" and ((live.cpu_pct or 0) > 90 or (live.ram_pct or 0) > 92):
        live.health = "warning"
    return live


def _str_or_none(value: Any) -> str | None:
    return str(value) if value not in (None, "") else None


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
            "bios_serial": bios_serial,
        }
        out["os"] = {
            "name": os_.get("name") or "",
            "version": os_.get("display_version") or os_.get("version") or "",
            "build": str(os_.get("build") or ""),
            "install_date": _str_or_none(os_.get("install_date")),
            "last_boot_at": _str_or_none(os_.get("last_boot_at")),
        }
        out["os_product_type"] = str(os_.get("product_type") or "")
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

    ips = parse_json_value(items[KEY_IPS].get("lastvalue")) if KEY_IPS in items else None
    if isinstance(ips, list):
        out["ips"] = [
            {
                "interface": str(i.get("interface") or ""),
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
        out["software"] = [
            {
                "name": str(s.get("name") or ""),
                "version": str(s.get("version") or ""),
                "publisher": str(s.get("publisher") or ""),
                "installed_on": _str_or_none(s.get("installed_on")),
            }
            for s in sw
            if isinstance(s, dict) and s.get("name")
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
    if isinstance(sec, dict):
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
        }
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


def map_logons(value: Any) -> list[LiveLogon]:
    """orbit.logons: [{at, event, user, domain, logon_type, source_ip, source_host, logon_id}]."""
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
            )
        )
    return out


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
    """Firewall SNMP items from the Orbit firewall template: system.cpu.util, vm.memory.util,
    system.uptime, fw.sessions, fw.threats.24h, fw.firmware and vpn.tunnel.status[<name>]."""
    fl = FirewallLive(wan=wans)
    available = None
    if host:
        ifaces = host.get("interfaces") or []
        snmp = [i for i in ifaces if str(i.get("type")) == "2"]
        if snmp:
            available = str(snmp[0].get("available"))
    fl.snmp_connected = available == "1"
    fl.online = "online" if available == "1" else ("offline" if available == "2" else "unknown")
    for key, it in items.items():
        v = it.get("lastvalue")
        if key.startswith(KEY_CPU):
            fl.cpu_pct = _float(v)
        elif key.startswith(KEY_RAM):
            fl.mem_pct = _float(v)
        elif key.startswith("system.uptime") or key.startswith("system.net.uptime"):
            f = _float(v)
            fl.uptime_seconds = int(f) if f is not None else None
        elif key == "fw.sessions":
            f = _float(v)
            fl.sessions = int(f) if f is not None else None
        elif key == "fw.threats.24h":
            f = _float(v)
            fl.threats_24h = int(f) if f is not None else None
        elif key == "fw.firmware":
            fl.firmware = str(v) or None
        elif key.startswith("vpn.tunnel.status[") and key.endswith("]"):
            fl.vpn_tunnels.append({"name": key[len("vpn.tunnel.status[") : -1], "up": str(v) == "1"})
    fl.firmware = fl.firmware or fw.firmware
    fl.api_connected = False  # API connectors arrive in phase 4.
    if fl.online == "offline":
        fl.health = "critical"
    elif fl.online == "unknown":
        fl.health = "unknown"
    else:
        fl.health = health_from_problems(problems)
        if fl.health == "ok" and ((fl.cpu_pct or 0) > 85 or (fl.mem_pct or 0) > 90):
            fl.health = "warning"
    return fl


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


def guess_type(host_items: dict[str, dict[str, Any]], inventory: dict[str, Any]) -> str:
    if KEY_SESSIONS in host_items:
        return "rdp_server"
    os_name = str((inventory.get("os") or {}).get("name") or "")
    if inventory.get("os_product_type") == "server" or "server" in os_name.lower():
        return "server"
    return "pc"


# ---- Provider ------------------------------------------------------------------------------


class ZabbixProvider(Provider):
    name = "zabbix"

    def __init__(self, client: ZabbixClient, probe_host: str = "orbit-probe", cache_seconds: float = 30.0) -> None:
        self.client = client
        self.probe_host = probe_host
        self.cache_seconds = cache_seconds
        self._cache: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self._logons_since: int | None = None  # Zabbix clock of the last logon history pull
        self._logons_pulled = 0.0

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
                },
            )
            out: dict[str, list[dict[str, Any]]] = {}
            for t in triggers or []:
                for h in t.get("hosts", []):
                    out.setdefault(str(h["hostid"]), []).append({"severity": t.get("priority", 0)})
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
            out[d.id] = map_device_live(items.get(d.zabbix_host_id, {}), now, problems.get(d.zabbix_host_id, []))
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
            it = items.get(s.zabbix_host_id or "", {}).get(KEY_SESSIONS)
            if it is None:
                continue
            clock = _clock(it)
            if clock is None or (now - clock).total_seconds() > AGENT_STALE_SECONDS:
                continue
            out[s.id] = map_sessions(it.get("lastvalue"))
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
        hostids = [ln.zabbix_host_id for ln in lines if ln.zabbix_host_id]
        try:
            items = self._items(hostids)
            probe = self._probe_items()
            outside = map_outside(self._outside_items(), utcnow())
        except ZabbixError:
            return {ln.id: LineLive() for ln in lines}
        out: dict[int, LineLive] = {}
        for ln in lines:
            lv = map_line_live(ln, items.get(ln.zabbix_host_id or "", {}), probe, outside)
            ping = items.get(ln.zabbix_host_id or "", {}).get(KEY_ICMP)
            if ping is not None:
                lv.uptime_pct_30d = self._uptime_30d(str(ping["itemid"]))
            out[ln.id] = lv
        return out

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
        hostids = [f.zabbix_host_id for f in firewalls if f.zabbix_host_id]
        line_states = self.line_live(lines)
        try:
            items = self._items(hostids)
            problems = self._problems(hostids)
            hosts = {
                str(h["hostid"]): h
                for h in (
                    self.client.host_get(hostids=hostids, selectInterfaces=["type", "available"]) if hostids else []
                )
            }
        except ZabbixError:
            return {f.id: FirewallLive() for f in firewalls}
        out: dict[int, FirewallLive] = {}
        for fw in firewalls:
            wans = []
            for n, ln in enumerate(sorted((x for x in lines if x.firewall_id == fw.id), key=lambda x: x.id), start=1):
                lv = line_states.get(ln.id, LineLive())
                wans.append(WanLive(ln.firewall_port or f"wan{n}", ln.id, lv.state, lv.rx_bps, lv.tx_bps))
            hid = fw.zabbix_host_id or ""
            out[fw.id] = map_firewall_live(fw, items.get(hid, {}), hosts.get(hid), problems.get(hid, []), wans)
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

    def device_metrics(self, device: Device, metric: str, range_: str) -> Points:
        matchers: dict[str, Any] = {
            "cpu": lambda k: k == KEY_CPU,
            "ram": lambda k: k == KEY_RAM,
            "rx": lambda k: k.startswith(KEY_NET_IN),
            "tx": lambda k: k.startswith(KEY_NET_OUT),
            "latency": lambda k: k.startswith(KEY_ICMP_SEC),
        }
        scale = 1000.0 if metric == "latency" else 1.0
        return self._series(device.zabbix_host_id, matchers[metric], range_, scale)

    def line_metrics(self, line: Line, metric: str, range_: str) -> Points:
        matchers: dict[str, Any] = {
            "latency": lambda k: k == KEY_ICMP_SEC,
            "loss": lambda k: k == KEY_ICMP_LOSS,
            "rx": lambda k: k.startswith(KEY_NET_IN),
            "tx": lambda k: k.startswith(KEY_NET_OUT),
        }
        scale = 1000.0 if metric == "latency" else 1.0
        return self._series(line.zabbix_host_id, matchers[metric], range_, scale)

    def test_firewall(self, firewall: Firewall, snmp: dict[str, Any] | None, api_token: str | None) -> FirewallTest:
        api_ok = bool(api_token) and tcp_reachable(firewall.mgmt_ip, 443)
        snmp_ok = False
        msgs = []
        if firewall.zabbix_host_id:
            try:
                hosts = self.client.host_get(hostids=[firewall.zabbix_host_id], selectInterfaces=["type", "available"])
                ifaces = hosts[0].get("interfaces", []) if hosts else []
                snmp_ok = any(str(i.get("type")) == "2" and str(i.get("available")) == "1" for i in ifaces)
            except ZabbixError as exc:
                msgs.append(str(exc))
        else:
            msgs.append("Firewall is not linked to a Zabbix host yet, so SNMP could not be checked.")
        if not api_token:
            msgs.append("No API token saved.")
        elif not api_ok:
            msgs.append(f"HTTPS port 443 on {firewall.mgmt_ip} is not reachable.")
        return FirewallTest(snmp_ok=snmp_ok, api_ok=api_ok, message=" ".join(msgs) or "SNMP and API reachable.")


# ---- Host sync ------------------------------------------------------------------------------


@dataclass
class SyncResult:
    created: int = 0
    updated: int = 0


def sync_hosts(db: Session, client: ZabbixClient) -> SyncResult:
    """Upsert Zabbix hosts that run the Orbit agent into Orbit devices.
    New hosts land as 'pending'. Identity is the BIOS serial from orbit.inventory, else the host name."""
    result = SyncResult()
    hosts = client.host_get()
    if not hosts:
        return result
    hostids = [str(h["hostid"]) for h in hosts]
    items = index_items(
        client.item_get(hostids=hostids, search={"key_": ["orbit.", "agent.ping"]}, searchByAny=True, startSearch=True)
    )
    linked = {x for x in db.scalars(select(Line.zabbix_host_id)).all() if x} | {
        x for x in db.scalars(select(Firewall.zabbix_host_id)).all() if x
    }
    for h in hosts:
        hid = str(h["hostid"])
        host_items = items.get(hid, {})
        if hid in linked or (KEY_INVENTORY not in host_items and KEY_PING not in host_items):
            continue  # not an agent host (line / firewall / probe)
        inv = map_inventory(host_items)
        host_name = str(h.get("host") or h.get("name"))[:128]
        device_key = (inv.get("device_key") or f"ZABBIX-{host_name}")[:128]
        device = db.scalar(select(Device).where(Device.device_key == device_key))
        if device is None:
            device = db.scalar(select(Device).where(Device.zabbix_host_id == hid))
            if device is not None and device.device_key.startswith("ZABBIX-") and inv.get("device_key"):
                device.device_key = device_key  # inventory arrived after the first sync
        if device is None:
            device = Device(
                device_key=device_key,
                serial=inv.get("serial") or device_key,
                hostname=host_name,
                type=guess_type(host_items, inv),
                state="pending",
                discovered_by="agent",
            )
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
        else:
            result.updated += 1
            if device.type in ("pc", "unknown") and KEY_SESSIONS in host_items:
                device.type = "rdp_server"
        device.zabbix_host_id = hid
        if device.discovered_by == "scan":
            device.discovered_by = "agent"
            if device.type == "unknown":
                device.type = guess_type(host_items, inv)
        for field_name in (
            "serial",
            "hardware",
            "os",
            "ips",
            "software",
            "open_ports",
            "security",
            "agent_version",
            "mesh_node_id",
        ):
            if field_name in inv:
                setattr(device, field_name, inv[field_name])
        if inv.get("ips"):
            device.primary_ip = primary_ip_from(inv["ips"]) or device.primary_ip
        ping = host_items.get(KEY_PING)
        seen = _clock(ping) if ping else None
        if seen and (device.last_seen_at is None or seen > device.last_seen_at):
            device.last_seen_at = seen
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
