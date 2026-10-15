"""PC placement: is every PC in the room it was assigned to, and used only for its role?

Orbit has no single exact "room" signal for a PC, so each check scores the rooms from several signals (WEIGHTS below,
strongest first) and compares the best one with the PC's assigned room (Device.room_id):

- **Room IP range** (Locations -> room -> IP ranges): an address inside a room's range points to that room.
- **Network tied to a room** (Networks page): the same, one subnet per room. A network tied only to a branch is a
  branch check: an address on another branch's network says "moved", without naming a room.
- **Switch port** (managed switches, SNMP MAC table; app/switches.py, uplinks ignored): the same port as the baseline
  confirms the room; a port another PC had in its baseline points to that PC's room; any other port says "moved".
- **Monitor serial (EDID) as a desk anchor**: a monitor that was on another PC (its baseline) in room X now on this
  PC points to room X; none of this PC's own monitors left says "the desk may have changed".
- **Gateway** (orbit.ips gateway + the ARP entry for it in orbit.neighbors): another gateway, or the same gateway IP
  answering from another MAC, says "segment changed".
- **Neighbour vote** (orbit.neighbors MACs -> approved PCs' rooms): only with 3+ known neighbours and 60% agreeing,
  and weak, because a subnet shared by several rooms sees every room.

The baseline is how the PC looked when it was last known in place (first check without contrary evidence after it was
approved or moved; "Accept new position" takes the current view). Noise guards: "moved" needs MOVED_CONFIDENCE on
MOVED_STREAK checks in a row; a PC that is offline, or has sent nothing since the last check, keeps its status; "Allow
for a while" (snooze) holds the alerts back until it ends.

**Wrong role:** a PC (pc / shared PC / RDP client; servers host trading apps for RDP users by design) that is not a
trading PC and not in a trading room, but has an address on a trading network, sees an exchange-line gateway in its
ARP table, or used a trading app (app setting placement.trading_apps) today or yesterday, is "Used as a trading PC".
Office rooms are checked only once at least one room is marked as a trading room (until then Orbit doesn't know where
trading belongs); server rooms always. A trading PC outside a trading room is only noted.

Alerts go to app/alerts.py (rules placement.moved / placement.possible_move, key placement:<id>; placement.role_misuse,
key role:<id>). evaluate_all() runs from the live loop at most every RUN_EVERY seconds (maybe_run).
"""

from __future__ import annotations

import ipaddress
import logging
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from . import alerts
from .agent_networks import is_vbox_nat, is_virtual_adapter
from .app_settings import get_setting
from .discovery import KEY_NEIGHBORS, parse_neighbors
from .market_hours import IST
from .models import AppUsageDay, Branch, Device, DevicePlacement, Line, Network, PlacementHistory, Room, RoomIpRange
from .providers.base import Provider
from .rdp_clients import is_rdp_only
from .switches import mac_index, match_ports, norm_mac
from .timeutil import as_utc, utcnow

log = logging.getLogger("orbit.placement")

# Weight of each signal (points for one room). One table so they can be tuned together.
WEIGHTS: dict[str, int] = {
    "switch_same": 70,  # still on its baseline switch port
    "switch_room": 70,  # on a port that was another PC's port in room X
    "range": 60,  # an address inside room X's IP range
    "network_room": 60,  # an address on a network tied to room X (as explicit as an IP range)
    "network_branch": 50,  # an address on another branch's network (no room named)
    "monitor_anchor": 50,  # a monitor that was on a PC in room X
    "switch_changed": 40,  # on another switch port than the baseline (no room named)
    "gateway_changed": 30,  # another gateway, or the gateway answers from another MAC (no room named)
    "monitors_gone": 25,  # none of the baseline monitors is connected (no room named)
    "monitor_same": 0,  # a baseline monitor is still connected: it travels with the PC, so it proves nothing
    "neighbours": 15,  # most known neighbours are in room X
}
MOVED_CONFIDENCE = 60  # "moved" needs at least this confidence ...
MOVED_STREAK = 2  # ... on this many checks in a row
POSSIBLE_MIN = 20  # below this, contrary evidence is noise: the PC is in place
NEIGHBOUR_MIN = 3
NEIGHBOUR_SHARE = 0.6
RUN_EVERY = 300.0  # seconds between two checks of all PCs
NEIGHBOUR_MAX_AGE = timedelta(days=1)

CHECKED_TYPES = ("pc", "shared_pc", "rdp_client", "server", "rdp_server")
ROLE_TYPES = ("pc", "shared_pc", "rdp_client")  # servers host trading apps for RDP users: their job
VOTER_TYPES = ("pc", "shared_pc", "rdp_client")
ROOM_KINDS = ("office", "trading", "server", "other")
STATUSES = ("ok", "possible_move", "moved", "role_misuse", "unknown")
TRADING_APPS_SETTING = "placement.trading_apps"
JUNK_SERIALS = {"0", "00000000", "0000000000", "default string", "none", "n/a", "serial"}

_run_lock = threading.Lock()
_last_run = 0.0


# ---- Context: everything one check of all PCs needs, read once -------------------------------------------------------


@dataclass
class Context:
    now: datetime
    rooms: dict[int, Room]
    ranges: list[tuple[int, int, RoomIpRange]]  # (first, last, row) as integers
    networks: list[tuple[ipaddress.IPv4Network, Network]]  # most specific first
    exchange_gateways: dict[str, str]  # gateway IP -> line name
    devices: list[Device]  # every approved device (for anchors and votes)
    placements: dict[int, DevicePlacement]
    neighbours: dict[int, list[tuple[str, str, str]]]  # device id -> [(ip, MAC, state)]
    ports: dict[int, dict[str, Any]]  # device id -> {switch_id, switch, port} (edge ports only)
    app_use: dict[int, list[tuple[str, str | None]]]  # device id -> [(process, product)] today and yesterday
    trading_apps: list[str]
    has_trading_room: bool
    branches: dict[int, Branch] = field(default_factory=dict)
    by_id: dict[int, Device] = field(default_factory=dict)
    macs: dict[str, Device] = field(default_factory=dict)
    use_ip_ranges: bool = True  # app setting placement.use_ip_ranges (request 101)
    monitor_anchor: dict[str, tuple[int, int]] = field(default_factory=dict)  # serial -> (device id, room id)
    port_anchor: dict[tuple[int, str], tuple[int, int]] = field(default_factory=dict)  # (switch, port) -> (dev, room)


def use_ip_ranges(db: Session) -> bool:
    """Request 101: is placement by room IP ranges on? (default yes; anything but false counts as on)"""
    from .app_settings import get_setting

    return get_setting(db, "placement.use_ip_ranges") is not False


def _ip_int(value: str) -> int:
    return int(ipaddress.IPv4Address(value))


def parse_range(start: str, end: str | None = None) -> tuple[str, str]:
    """ "192.168.5.10" + "192.168.5.40", a CIDR "192.168.5.0/26" (its first..last address) or one address ->
    (first, last) as text. ValueError with a plain message when it isn't one IPv4 range."""
    text = (start or "").strip()
    if "/" in text:
        if end and end.strip():
            raise ValueError("Give either a network like 192.168.5.0/26 or a first and last address")
        try:
            net = ipaddress.IPv4Network(text, strict=False)
        except ValueError as exc:
            raise ValueError(f"{text} is not an IPv4 network") from exc
        first, last = net.network_address, net.broadcast_address
    else:
        try:
            first = ipaddress.IPv4Address(text)
            last = ipaddress.IPv4Address((end or "").strip() or text)
        except ValueError as exc:
            raise ValueError("Use IPv4 addresses like 192.168.5.10") from exc
    if int(last) < int(first):
        raise ValueError("The last address comes before the first one")
    if int(last) - int(first) >= 65536:
        raise ValueError("A room range can hold at most 65,536 addresses (a /16)")
    return str(first), str(last)


def overlapping(db: Session, first: str, last: str, exclude_id: int | None = None) -> RoomIpRange | None:
    """The first saved range that shares an address with first..last (any room), or None."""
    a, b = _ip_int(first), _ip_int(last)
    for r in db.scalars(select(RoomIpRange)).all():
        if exclude_id is not None and r.id == exclude_id:
            continue
        try:
            if _ip_int(r.start_ip) <= b and a <= _ip_int(r.end_ip):
                return r
        except ValueError:
            continue
    return None


def device_ipv4(d: Device) -> list[str]:
    """The PC's office IPv4 addresses: orbit.ips without virtual adapters and VirtualBox NAT, plus primary_ip."""
    out: list[str] = []
    entries = [e for e in (d.ips or []) if isinstance(e, dict)]
    raw = [str(e.get("ip") or "") for e in entries if not is_virtual_adapter(e) and not is_vbox_nat(e)]
    if d.primary_ip and not any(str(e.get("ip") or "") == d.primary_ip for e in entries):
        raw.append(d.primary_ip)
    for value in raw:
        try:
            ip = ipaddress.IPv4Address(value.split("%", 1)[0].strip())
        except ValueError:
            continue
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            continue
        if str(ip) not in out:
            out.append(str(ip))
    return out


def device_gateways(d: Device) -> list[str]:
    out: list[str] = []
    for e in d.ips or []:
        if not isinstance(e, dict) or is_virtual_adapter(e) or is_vbox_nat(e):
            continue
        try:
            gw = str(ipaddress.IPv4Address(str(e.get("gateway") or "").strip()))
        except ValueError:
            continue
        if gw != "0.0.0.0" and gw not in out:
            out.append(gw)
    return out


def monitor_serials(hardware: Any) -> list[str] | None:
    """Real EDID serials of the connected monitors; None when the agent sent no monitor list or no usable serial
    (a monitor that is off or has no serial is "no data", not "monitors gone")."""
    mons = hardware.get("monitors") if isinstance(hardware, dict) else None
    if not isinstance(mons, list) or not mons:
        return None
    out: list[str] = []
    for m in mons:
        s = str(m.get("serial") or "").strip() if isinstance(m, dict) else ""
        if len(s) >= 4 and s.lower() not in JUNK_SERIALS and s.strip("0") and s not in out:
            out.append(s)
    return out or None


def _norm_app(value: str) -> str:
    v = value.strip().lower()
    return v[:-4] if v.endswith(".exe") else v


def matches_trading_app(name: str, process: str, product: str | None) -> bool:
    """A trading-app name (e.g. "ODIN") matches the process ("odin", "ODIN.exe", "odindiet" for names of 4+ letters)
    or a word of the product name ("ODIN Diet")."""
    n = name.strip().lower()
    if not n:
        return False
    p = _norm_app(process)
    if p == n or (len(n) >= 4 and p.startswith(n)):
        return True
    words = re.split(r"[^0-9a-z]+", (product or "").lower())
    return n in words


def trading_apps(db: Session) -> list[str]:
    value = get_setting(db, TRADING_APPS_SETTING)
    return [str(v).strip() for v in value if str(v).strip()] if isinstance(value, list) else []


def fetch_neighbours(provider: Provider, devices: list[Device], now: datetime) -> dict[int, list[tuple[str, str, str]]]:
    """The agents' ARP tables (orbit.neighbors) per device id. Zabbix mode only; {} when they can't be read."""
    client = getattr(provider, "client", None)
    by_host = {str(d.zabbix_host_id): d for d in devices if d.zabbix_host_id and d.discovered_by == "agent"}
    if client is None or not hasattr(client, "item_get") or not by_host:
        return {}
    try:
        items = client.item_get(
            hostids=sorted(by_host), filter={"key_": [KEY_NEIGHBORS]}, output=["hostid", "lastvalue", "lastclock"]
        )
    except Exception:
        log.warning("placement: neighbour tables not read", exc_info=True)
        return {}
    out: dict[int, list[tuple[str, str, str]]] = {}
    for it in items or []:
        d = by_host.get(str(it.get("hostid")))
        try:
            clock = int(it.get("lastclock") or 0)
        except (TypeError, ValueError):
            clock = 0
        if d is None or clock <= 0 or now.timestamp() - clock > NEIGHBOUR_MAX_AGE.total_seconds():
            continue
        rows = parse_neighbors(it.get("lastvalue"))
        if rows:
            out[d.id] = rows
    return out


def fetch_ports(provider: Provider, devices: list[Device]) -> dict[int, dict[str, Any]]:
    """Device id -> the managed-switch edge port its MAC is on (uplinks ignored). {} without switch data."""
    switches = [d for d in devices if d.type == "switch"]
    if not switches:
        return {}
    try:
        live = provider.switch_live(switches, devices)
    except Exception:
        log.warning("placement: switch ports not read", exc_info=True)
        return {}
    index = mac_index(devices)
    names = {s.hostname.strip().upper() for s in switches}
    out: dict[int, dict[str, Any]] = {}
    for sw in switches:
        sl = live.get(sw.id)
        if sl is None:
            continue
        for m in match_ports(sl, index, names):
            if m.device is not None and not m.uplink and m.device.id not in out:
                out[m.device.id] = {"switch_id": sw.id, "switch": sw.hostname, "port": m.port.name}
    return out


def _app_use(db: Session, now: datetime) -> dict[int, list[tuple[str, str | None]]]:
    since = (as_utc(now).astimezone(IST) - timedelta(days=1)).date()
    out: dict[int, list[tuple[str, str | None]]] = {}
    for device_id, app, title in db.execute(
        select(AppUsageDay.device_id, AppUsageDay.app, AppUsageDay.app_title).where(AppUsageDay.day >= since)
    ).tuples():
        out.setdefault(device_id, []).append((app, title))
    return out


def rooms_context(db: Session, now: datetime | None = None) -> Context:
    """Rooms and branches only: enough for the plain-English lines (headline, room_text). No devices, no provider."""
    rooms = {r.id: r for r in db.scalars(select(Room).options(selectinload(Room.branch))).all()}
    ctx = Context(
        now=now or utcnow(),
        rooms=rooms,
        ranges=[],
        networks=[],
        exchange_gateways={},
        devices=[],
        placements={},
        neighbours={},
        ports={},
        app_use={},
        trading_apps=[],
        has_trading_room=any(r.kind == "trading" for r in rooms.values()),
    )
    ctx.branches = {b.id: b for b in db.scalars(select(Branch)).all()}
    return ctx


def build_context(db: Session, provider: Provider | None, now: datetime | None = None) -> Context:
    now = now or utcnow()
    rooms = {r.id: r for r in db.scalars(select(Room).options(selectinload(Room.branch))).all()}
    ranges: list[tuple[int, int, RoomIpRange]] = []
    for r in db.scalars(select(RoomIpRange)).all():
        try:
            ranges.append((_ip_int(r.start_ip), _ip_int(r.end_ip), r))
        except ValueError:
            continue
    networks: list[tuple[ipaddress.IPv4Network, Network]] = []
    for n in db.scalars(select(Network)).all():
        try:
            net = ipaddress.ip_network(n.cidr, strict=False)
        except ValueError:
            continue
        if isinstance(net, ipaddress.IPv4Network):
            networks.append((net, n))
    networks.sort(key=lambda x: -x[0].prefixlen)
    gateways: dict[str, str] = {}
    for ln in db.scalars(select(Line).where(Line.kind == "exchange", Line.gateway_ip.is_not(None))).all():
        gw = (ln.gateway_ip or "").strip()
        if gw:
            gateways.setdefault(gw, ln.name)
    devices = list(
        db.scalars(select(Device).options(selectinload(Device.room)).where(Device.state == "approved")).all()
    )
    placements = {p.device_id: p for p in db.scalars(select(DevicePlacement)).all()}
    ctx = Context(
        now=now,
        rooms=rooms,
        ranges=ranges,
        networks=networks,
        exchange_gateways=gateways,
        devices=devices,
        placements=placements,
        neighbours=fetch_neighbours(provider, devices, now) if provider is not None else {},
        ports=fetch_ports(provider, devices) if provider is not None else {},
        app_use=_app_use(db, now),
        trading_apps=trading_apps(db),
        has_trading_room=any(r.kind == "trading" for r in rooms.values()),
    )
    ctx.branches = {b.id: b for b in db.scalars(select(Branch)).all()}
    ctx.use_ip_ranges = use_ip_ranges(db)
    ctx.macs = mac_index(devices)
    ctx.by_id = {d.id: d for d in devices}
    for p in placements.values():
        base = p.baseline if isinstance(p.baseline, dict) else None
        if base is None or p.device_id not in ctx.by_id:
            continue
        room_id = base.get("room_id")
        if not isinstance(room_id, int):
            continue
        for s in base.get("monitors") or []:
            ctx.monitor_anchor.setdefault(str(s), (p.device_id, room_id))
        sw = base.get("switch")
        if isinstance(sw, dict) and sw.get("switch_id") is not None:
            ctx.port_anchor.setdefault((int(sw["switch_id"]), str(sw.get("port"))), (p.device_id, room_id))
    return ctx


# ---- One PC: the evidence -----------------------------------------------------------------------------------------


@dataclass
class Assessment:
    evidence: list[dict[str, Any]]
    role: list[dict[str, Any]]
    snapshot: dict[str, Any]
    scores: dict[int, int]
    observed_room_id: int | None
    confidence: int
    misuse: bool
    misuse_text: str | None


def room_text(ctx: Context, room_id: int | None, home: int | None = None) -> str:
    """ "Room 2", or "Branch 2 → Room 2" when it is in another branch than room `home`."""
    room = ctx.rooms.get(room_id) if room_id is not None else None
    if room is None:
        return "an unknown room"
    other = ctx.rooms.get(home) if home is not None else None
    if other is not None and other.branch_id != room.branch_id and room.branch is not None:
        return f"{room.branch.name} → {room.name}"
    return room.name


def _host(d: Device) -> str:
    return d.alias or d.hostname


def _network_of(ctx: Context, ip: str) -> Network | None:
    """The smallest known network that holds the address."""
    addr = ipaddress.IPv4Address(ip)
    return next((row for net, row in ctx.networks if addr in net), None)


def assess(ctx: Context, d: Device) -> Assessment:
    assigned = d.room_id
    row = ctx.placements.get(d.id)
    base = row.baseline if row is not None and isinstance(row.baseline, dict) else None
    if base is not None and base.get("room_id") != assigned:
        base = None  # the room was changed since: the old baseline says nothing about the new room
    ev: list[dict[str, Any]] = []

    def add(
        signal: str, room_id: int | None, text: str, weight: int | None = None, against: bool | None = None
    ) -> None:
        w = WEIGHTS[signal] if weight is None else weight
        if against is None:
            against = room_id != assigned
        ev.append({"signal": signal, "room_id": room_id, "weight": w, "text": text, "against": against})

    ips = device_ipv4(d)
    # IP ranges and networks.
    for ip in ips:
        n = _ip_int(ip)
        for first, last, r in ctx.ranges if ctx.use_ip_ranges else []:
            if first <= n <= last:
                add("range", r.room_id, f"IP {ip} is in {room_text(ctx, r.room_id, assigned)}'s IP range")
                break
        net_row = _network_of(ctx, ip)
        if net_row is None:
            continue
        net_name = net_row.name or net_row.cidr
        if net_row.room_id is not None and net_row.room_id in ctx.rooms:
            room = room_text(ctx, net_row.room_id, assigned)
            add("network_room", net_row.room_id, f"IP {ip} is on {net_name}, the network of {room}")
        elif net_row.branch_id is not None:
            home = ctx.rooms.get(assigned) if assigned is not None else None
            if home is not None and home.branch_id != net_row.branch_id:
                branch = ctx.branches.get(net_row.branch_id)
                bname = branch.name if branch is not None else "another branch"
                add("network_branch", None, f"IP {ip} is on {net_name}, a network of {bname}", against=True)

    # Switch port.
    port = ctx.ports.get(d.id)
    if port is not None:
        where = f"switch {port['switch']} port {port['port']}"
        bsw = base.get("switch") if base is not None else None
        if isinstance(bsw, dict) and bsw.get("switch_id") == port["switch_id"] and bsw.get("port") == port["port"]:
            add("switch_same", assigned, f"Still on {where}", against=False)
        else:
            anchor = ctx.port_anchor.get((int(port["switch_id"]), str(port["port"])))
            if anchor is not None and anchor[0] != d.id and anchor[1] in ctx.rooms:
                owner = ctx.by_id.get(anchor[0])
                add(
                    "switch_room",
                    anchor[1],
                    f"Now on {where}, which was {_host(owner) if owner else 'another PC'}'s port in "
                    f"{room_text(ctx, anchor[1], assigned)}",
                )
            elif isinstance(bsw, dict):
                was = f"switch {bsw.get('switch')} port {bsw.get('port')}"
                add("switch_changed", None, f"Now on {where} (was {was})", against=True)

    # Monitors (EDID serials).
    serials = monitor_serials(d.hardware)
    if serials is not None:
        own = [str(s) for s in (base.get("monitors") or [])] if base is not None else []
        for s in serials:
            anchor = ctx.monitor_anchor.get(s)
            if s in own:
                add("monitor_same", assigned, f"Monitor serial {s} is still connected", against=False)
            elif anchor is not None and anchor[0] != d.id and anchor[1] in ctx.rooms:
                owner = ctx.by_id.get(anchor[0])
                add(
                    "monitor_anchor",
                    anchor[1],
                    f"Monitor serial {s} was on {_host(owner) if owner else 'another PC'} in "
                    f"{room_text(ctx, anchor[1], assigned)}",
                )
        if own and not any(s in serials for s in own):
            add(
                "monitors_gone",
                None,
                f"None of its monitors is connected any more (was {', '.join(own[:3])}): the desk may have changed",
                against=True,
            )

    # Gateway (IP, and its MAC from the ARP table).
    neigh = ctx.neighbours.get(d.id, [])
    arp = {ip: mac for ip, mac, _ in neigh}
    gws = device_gateways(d)
    gw_now = [{"ip": g, "mac": arp.get(g)} for g in gws]
    if base is not None:
        before = [g for g in base.get("gateways") or [] if isinstance(g, dict) and g.get("ip")]
        b_ips = {str(g["ip"]) for g in before}
        if before and gws and not b_ips & set(gws):
            text = f"Gateway changed from {', '.join(sorted(b_ips))} to {', '.join(gws)}"
            add("gateway_changed", None, text, against=True)
        else:
            for g in before:
                now_mac, was = arp.get(str(g["ip"])), g.get("mac")
                if str(g["ip"]) in gws and now_mac and was and norm_mac(now_mac) != norm_mac(was):
                    add(
                        "gateway_changed",
                        None,
                        f"Gateway {g['ip']} answers from another device now (MAC {now_mac}, was {was})",
                        against=True,
                    )
                    break

    # Neighbour vote (weak).
    votes: Counter[int] = Counter()
    for _, mac, _ in neigh:
        other = ctx.macs.get(mac)
        if other is None or other.id == d.id or other.type not in VOTER_TYPES or other.room_id is None:
            continue
        votes[other.room_id] += 1
    known = sum(votes.values())
    if known >= NEIGHBOUR_MIN:
        top, n = votes.most_common(1)[0]
        if n / known >= NEIGHBOUR_SHARE:
            add("neighbours", top, f"{n} of {known} known neighbours are in {room_text(ctx, top, assigned)}")

    # Scores and confidence: the best other room (plus the "moved, room unknown" signals) against the assigned room.
    scores: dict[int, int] = {}
    roomless = 0
    for e in ev:
        if e["room_id"] is not None:
            scores[e["room_id"]] = scores.get(e["room_id"], 0) + int(e["weight"])
        elif e["against"]:
            roomless += int(e["weight"])
    support = scores.get(assigned, 0) if assigned is not None else 0
    others = {rid: s for rid, s in scores.items() if rid != assigned}
    best = max(others, key=lambda rid: (others[rid], -rid)) if others else None
    best_other = others[best] if best is not None else 0
    confidence = max(0, min(100, best_other + roomless - support))
    if confidence < POSSIBLE_MIN:
        observed = assigned  # in place (or no contrary evidence worth a look)
    elif best is not None and best_other > support:
        observed = best
    else:
        observed = None  # it seems to have moved, but no signal names the room
    if d.keep_in_room:  # request 102: placed by hand, never "in the wrong room" (the evidence is still shown)
        confidence, observed = 0, assigned

    role, misuse, misuse_text = _assess_role(ctx, d, ips, gws, neigh)
    snapshot = {
        "room_id": assigned,
        "ips": ips,
        "gateways": gw_now,
        "monitors": serials if serials is not None else (base.get("monitors") if base is not None else []),
        "switch": port if port is not None else (base.get("switch") if base is not None else None),
    }
    return Assessment(ev, role, snapshot, scores, observed, confidence, misuse, misuse_text)


def _assess_role(
    ctx: Context, d: Device, ips: list[str], gws: list[str], neigh: list[tuple[str, str, str]]
) -> tuple[list[dict[str, Any]], bool, str | None]:
    room = ctx.rooms.get(d.room_id) if d.room_id is not None else None
    kind = room.kind if room is not None else "office"
    out: list[dict[str, Any]] = []
    if d.trading_pc:
        if ctx.has_trading_room and kind != "trading":
            text = "Marked as a trading PC, but its room is not a trading room"
            out.append({"signal": "role.trading_pc_outside", "text": text})
        return out, False, None
    if d.type not in ROLE_TYPES or kind == "trading":
        return out, False, None
    for ip in ips:
        net = _network_of(ctx, ip)
        if net is not None and net.purpose == "trading":
            text = f"IP {ip} is on the trading network {net.name or net.cidr}"
            out.append({"signal": "role.trading_network", "text": text})
    seen = {ip for ip, _, _ in neigh} | set(gws)
    for gw, line in sorted(ctx.exchange_gateways.items()):
        if gw in seen:
            out.append(
                {"signal": "role.exchange_gateway", "text": f"It reaches the exchange line gateway {gw} ({line})"}
            )
    used: list[str] = []
    for process, product in ctx.app_use.get(d.id, []):
        for name in ctx.trading_apps:
            if name not in used and matches_trading_app(name, process, product):
                used.append(name)
    for name in used:
        out.append({"signal": "role.trading_app", "text": f"Trading app {name} was used on it today or yesterday"})
    # Office rooms only once a trading room exists (until then Orbit doesn't know where trading belongs).
    active = kind == "server" or ctx.has_trading_room
    if not out or not active:
        return out, False, None
    text = "Server-room PC used as a trading PC" if kind == "server" else "Used as a trading PC"
    return out, True, text


# ---- Applying a check: status, streak, baseline, history, alerts ----------------------------------------------------


def _row(db: Session, ctx: Context, d: Device) -> DevicePlacement:
    row = ctx.placements.get(d.id) or db.get(DevicePlacement, d.id)
    if row is None:
        row = DevicePlacement(device_id=d.id, status="unknown", confidence=0, evidence=[], mismatch_streak=0)
        db.add(row)
        ctx.placements[d.id] = row
    return row


def history(
    db: Session,
    device_id: int,
    kind: str,
    *,
    from_room: int | None = None,
    to_room: int | None = None,
    by: str = "",
    note: str | None = None,
    at: datetime | None = None,
) -> None:
    db.add(
        PlacementHistory(
            device_id=device_id,
            at=at or utcnow(),
            kind=kind,
            from_room_id=from_room,
            to_room_id=to_room,
            by_user=by,
            note=note[:500] if note else None,
        )
    )


def _merge_baseline(base: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
    """The baseline kept current while the PC is clearly in place: new values win, a gateway MAC that is unknown now
    keeps the one seen before."""
    out = {**base, **{k: v for k, v in snap.items() if v}}
    old_macs = {str(g.get("ip")): g.get("mac") for g in base.get("gateways") or [] if isinstance(g, dict)}
    if snap.get("gateways"):
        out["gateways"] = [
            {"ip": g.get("ip"), "mac": g.get("mac") or old_macs.get(str(g.get("ip")))}
            for g in snap["gateways"]
            if isinstance(g, dict)
        ]
    return out


def is_snoozed(row: DevicePlacement | None, now: datetime | None = None) -> bool:
    return row is not None and row.snooze_until is not None and as_utc(row.snooze_until) > (now or utcnow())


def headline(ctx: Context, d: Device, row: DevicePlacement) -> str:
    obs = row.observed if isinstance(row.observed, dict) else {}
    room_status = obs.get("room_status", row.status)
    assigned = room_text(ctx, d.room_id)
    seen = room_text(ctx, row.observed_room_id, d.room_id)
    if row.status == "role_misuse":
        return f"{obs.get('role_text') or 'Used as a trading PC'}."
    if room_status == "moved":
        return f"Belongs to {assigned} but is now in {seen}. Move it back or change its room."
    if room_status == "possible_move":
        if row.observed_room_id not in (None, d.room_id):
            return f"May have moved to {seen}."
        first = next((e["text"] for e in row.evidence or [] if e.get("against")), None)
        return f"May have moved: {first}." if first else "May have moved."
    if room_status == "unknown" or d.room_id is None:
        return "No room assigned yet." if d.room_id is None else "Not checked yet."
    return f"In place in {assigned}."


def _ensure_alert(db: Session, rule: str, key: str, **kw: Any) -> None:
    """One open alert per key: raised when missing; replaced when the rule changed (possible move -> moved)."""
    from .models import Alert

    cur = db.scalars(select(Alert).where(Alert.key == key, Alert.status.in_(alerts.OPEN))).first()
    if cur is not None and cur.rule == rule:
        return
    if cur is not None:
        alerts.resolve_alert(db, key=key, reason="Replaced by a newer placement alert")
    alerts.raise_alert(db, rule=rule, key=key, **kw)


def sync_alerts(db: Session, ctx: Context, d: Device, row: DevicePlacement) -> None:
    key_p, key_r = f"placement:{d.id}", f"role:{d.id}"
    obs = row.observed if isinstance(row.observed, dict) else {}
    room_status = obs.get("room_status", "ok")
    snoozed = is_snoozed(row, ctx.now)
    where = {"device_id": d.id, "room_id": d.room_id}
    detail = {"confidence": row.confidence, "seen_room_id": row.observed_room_id}
    if snoozed or room_status not in ("moved", "possible_move"):
        reason = f"Allowed for a while: {row.snooze_reason}" if snoozed else "Back in place"
        alerts.resolve_alert(db, key=key_p, reason=reason)
    elif room_status == "moved":
        _ensure_alert(
            db,
            "placement.moved",
            key_p,
            severity="warning",
            title=f"{_host(d)} belongs to {room_text(ctx, d.room_id)} but is now in "
            f"{room_text(ctx, row.observed_room_id, d.room_id)}",
            summary="Move it back or change its room.",
            detail=detail,
            **where,
        )
    else:
        _ensure_alert(
            db,
            "placement.possible_move",
            key_p,
            severity="info",
            title=f"{_host(d)} may have moved out of {room_text(ctx, d.room_id)}",
            summary=headline(ctx, d, row),
            detail=detail,
            **where,
        )
    if snoozed or not obs.get("misuse"):
        alerts.resolve_alert(
            db, key=key_r, reason="Allowed for a while" if snoozed else "No longer used as a trading PC"
        )
    else:
        _ensure_alert(
            db,
            "placement.role_misuse",
            key_r,
            severity="critical",
            title=f"{_host(d)}: {obs.get('role_text') or 'Used as a trading PC'}",
            summary="; ".join(e["text"] for e in (obs.get("role") or [])[:3]) or None,
            detail={"signals": [e["signal"] for e in obs.get("role") or []]},
            **where,
        )


def apply(db: Session, ctx: Context, d: Device, a: Assessment, *, fresh: bool = True) -> DevicePlacement:
    """Store one check: status with the 2-checks rule, baseline, history on changes, alerts."""
    now = ctx.now
    row = _row(db, ctx, d)
    prev_obs = row.observed if isinstance(row.observed, dict) else {}
    prev_room_status = prev_obs.get("room_status", "ok" if row.status in ("ok", "role_misuse") else row.status)
    prev_misuse = bool(prev_obs.get("misuse"))
    if row.snooze_until is not None and not is_snoozed(row, now):
        row.snooze_until = row.snooze_reason = row.snoozed_by = None  # "allowed for a while" ended

    base = row.baseline if isinstance(row.baseline, dict) else None
    if base is not None and base.get("room_id") != d.room_id:
        note = "The room was changed outside Placement: a new baseline is taken"
        history(db, d.id, "rebaselined", from_room=base.get("room_id"), to_room=d.room_id, note=note, at=now)
        row.baseline = base = None
        row.mismatch_streak = 0

    strong = a.confidence >= MOVED_CONFIDENCE and a.observed_room_id not in (None, d.room_id)
    if fresh:
        row.mismatch_streak = (row.mismatch_streak or 0) + 1 if strong else 0
    if d.room_id is None:
        room_status = "unknown"
    elif strong and row.mismatch_streak >= MOVED_STREAK:
        room_status = "moved"
    elif strong or a.confidence >= POSSIBLE_MIN:
        room_status = "possible_move"
    else:
        room_status = "ok"

    row.evidence = a.evidence
    row.confidence = a.confidence
    row.observed_room_id = a.observed_room_id
    row.observed = {
        **a.snapshot,
        "scores": {str(k): v for k, v in a.scores.items()},
        "seen_room_id": a.observed_room_id,
        "room_status": room_status,
        "misuse": a.misuse,
        "role_text": a.misuse_text,
        "role": a.role,
    }
    row.status = "role_misuse" if a.misuse else room_status
    row.last_checked_at = now
    if row.status in ("ok", "unknown"):
        row.first_mismatch_at = None
    elif row.first_mismatch_at is None or (prev_room_status == "ok" and not prev_misuse):
        row.first_mismatch_at = now

    if room_status == "ok":
        if base is None:
            row.baseline, row.baseline_at = dict(a.snapshot), now  # first check in place
        elif a.confidence == 0:
            # Small changes while clearly in place (a new monitor, another port in the room) keep the baseline current.
            row.baseline = _merge_baseline(base, a.snapshot)

    if room_status == "moved" and prev_room_status != "moved":
        history(
            db, d.id, "detected", from_room=d.room_id, to_room=a.observed_room_id, note=headline(ctx, d, row), at=now
        )
    elif room_status == "ok" and prev_room_status == "moved":
        note = "Back in its room" + (" after a move-back request" if row.move_back_requested_at else "")
        history(db, d.id, "resolved", from_room=prev_obs.get("seen_room_id"), to_room=d.room_id, note=note, at=now)
        row.move_back_requested_at = row.move_back_requested_by = None
    if a.misuse and not prev_misuse:
        history(db, d.id, "role_misuse", to_room=d.room_id, note=a.misuse_text, at=now)
    elif prev_misuse and not a.misuse:
        history(db, d.id, "resolved", to_room=d.room_id, note="No longer used as a trading PC", at=now)
    sync_alerts(db, ctx, d, row)
    db.flush()
    return row


def checked(d: Device) -> bool:
    """PCs and servers with the Orbit agent are checked (RDP-only and scan-found devices have no data for it)."""
    return d.state == "approved" and d.type in CHECKED_TYPES and d.discovered_by == "agent" and not is_rdp_only(d)


def _fresh(d: Device, row: DevicePlacement | None) -> bool:
    """New data since the last check (an offline PC, or one that sent nothing since, keeps its status)."""
    if d.last_online_state == "offline" or d.last_seen_at is None:
        return False
    return row is None or row.last_checked_at is None or as_utc(d.last_seen_at) > as_utc(row.last_checked_at)


def evaluate_device(
    db: Session, provider: Provider | None, d: Device, ctx: Context | None = None, force: bool = False
) -> DevicePlacement | None:
    """Check one PC. `force` (the "Check now" button) re-checks a PC that sent nothing new, without counting it as a
    second check in a row. An offline PC keeps its status. Flushes, does not commit."""
    if not checked(d):
        return None
    ctx = ctx or build_context(db, provider)
    row = ctx.placements.get(d.id)
    fresh = _fresh(d, row)
    if not fresh and (not force or d.last_online_state == "offline"):
        return row
    return apply(db, ctx, d, assess(ctx, d), fresh=fresh)


def evaluate_all(db: Session, provider: Provider | None, now: datetime | None = None) -> int:
    """Check every PC once (see the module doc). Returns how many were checked. Flushes, does not commit."""
    ctx = build_context(db, provider, now)
    n = 0
    for d in ctx.devices:
        if not checked(d) or not _fresh(d, ctx.placements.get(d.id)):
            continue
        try:
            with db.begin_nested():
                apply(db, ctx, d, assess(ctx, d))
            n += 1
        except Exception:  # one PC's odd data must not stop the others
            log.exception("placement check of device %s failed", d.id)
    _close_unchecked(db, {d.id for d in ctx.devices if checked(d)})
    return n


def recheck_flagged(db: Session, provider: Provider | None, only: int | None = None) -> int:
    """After a rule changed (IP ranges switched off, "Keep in this room"): re-assess the PCs that are flagged now (or
    just `only`), without needing new data and without counting a second check, so their alerts close at once.
    Flushes, does not commit."""
    ctx = build_context(db, provider)
    n = 0
    for d in ctx.devices:
        if only is not None and d.id != only:
            continue
        row = ctx.placements.get(d.id)
        if not checked(d) or row is None or row.status not in ("possible_move", "moved", "role_misuse"):
            continue
        apply(db, ctx, d, assess(ctx, d), fresh=False)
        n += 1
    return n


def _close_unchecked(db: Session, checked_ids: set[int]) -> None:
    """Placement alerts of PCs that are no longer checked (retired, back on Pending) close."""
    from .models import Alert

    rows = db.execute(
        select(Alert.key, Alert.device_id).where(Alert.rule.like("placement.%"), Alert.status.in_(alerts.OPEN))
    ).all()
    for key, device_id in rows:
        if device_id is not None and device_id not in checked_ids:
            alerts.resolve_alert(db, key=key, reason="The PC is no longer checked (retired or back on Pending)")


def maybe_run(db: Session, provider: Provider | None, force: bool = False) -> bool:
    """evaluate_all at most every RUN_EVERY seconds (the live loop, and the Placement page in demo mode). Commits;
    never raises; skips when another run is in progress."""
    global _last_run
    if not force and time.monotonic() - _last_run < RUN_EVERY:
        return False
    if not _run_lock.acquire(blocking=False):
        return False
    try:
        _last_run = time.monotonic()
        evaluate_all(db, provider)
        db.commit()
        return True
    except Exception:
        db.rollback()
        log.exception("placement check failed")
        return False
    finally:
        _run_lock.release()


def accept_position(
    db: Session, provider: Provider | None, d: Device, *, by: str, kind: str, from_room: int | None, note: str | None
) -> DevicePlacement:
    """ "Accept new position" and "Change its room": the PC's current view becomes its baseline in its (new) room, the
    status is in place, the placement alert closes, one history row. A wrong-role finding stays until the next check."""
    ctx = build_context(db, provider)
    a = assess(ctx, d)
    row = _row(db, ctx, d)
    now = ctx.now
    snap = {**a.snapshot, "room_id": d.room_id}
    row.baseline, row.baseline_at = snap, now
    row.mismatch_streak = 0
    row.confidence = 0
    row.observed_room_id = d.room_id
    row.evidence = [e for e in a.evidence if not e["against"]]
    obs = row.observed if isinstance(row.observed, dict) else {}
    row.observed = {**obs, **snap, "seen_room_id": d.room_id, "room_status": "ok"}
    row.status = "role_misuse" if obs.get("misuse") else "ok"
    if row.status == "ok":
        row.first_mismatch_at = None
    row.move_back_requested_at = row.move_back_requested_by = None
    row.last_checked_at = now
    history(db, d.id, kind, from_room=from_room, to_room=d.room_id, by=by, note=note, at=now)
    alerts.resolve_alert(db, key=f"placement:{d.id}", reason=note or "Position accepted", by=by)
    db.flush()
    return row
