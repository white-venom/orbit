"""Network devices page: managed switches, routers/firewalls, inferred unmanaged switches and gateways that
agents see but nobody added yet. Built from data Orbit already holds (the provider's cached SNMP/firewall
items, the Device / Firewall / Network / Line tables); it starts no polling of its own."""

from __future__ import annotations

import ipaddress
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .models import Device, Firewall, Line, Network
from .net_purpose import device_ips
from .placement import device_gateways
from .providers.base import DeviceLive, FirewallLive, Provider, SwitchLive
from .rdp_clients import fleet_live
from .schemas import (
    GatewayNotAddedOut,
    InferredSwitchOut,
    NetDevicesOut,
    NetDevicesSummaryOut,
    NetRouterOut,
    NetSwitchOut,
    UplinkLoadOut,
)
from .scope import Scope
from .switches import UPLINK_MAC_LIMIT, mac_index, match_ports, switch_out
from .timeutil import utcnow
from .views import firewall_out


def _uplink_load(out: NetSwitchOut) -> UplinkLoadOut | None:
    best: UplinkLoadOut | None = None
    for p in out.ports:
        if not p.uplink or not p.oper_up:
            continue
        bps = (p.rx_bps or 0.0) + (p.tx_bps or 0.0)
        if best is None or bps > best.bps:
            # Full duplex: the busier direction against the link speed.
            pct = (
                round(max(p.rx_bps or 0.0, p.tx_bps or 0.0) / (p.speed_mbps * 1_000_000) * 100, 1)
                if p.speed_mbps
                else None
            )
            best = UplinkLoadOut(port=p.name, bps=bps, pct=pct)
    return best


def _switch_card(
    d: Device, live: SwitchLive | None, state: DeviceLive, index: dict, names: set[str], scope: Scope
) -> NetSwitchOut:
    sw = switch_out(live, index, names, scope.sees_device) if live else None
    ports = sw.ports if sw else []
    card = NetSwitchOut(
        id=d.id,
        name=d.hostname,
        ip=d.primary_ip,
        online=state.online,  # type: ignore[arg-type]
        managed=sw is not None and bool(ports),
        model=live.model if live else None,
        firmware=live.firmware if live else None,
        uptime_seconds=(live.uptime_seconds if live else None) or state.uptime_seconds,
        ports_total=len(ports),
        ports_up=sum(1 for p in ports if p.admin_up and p.oper_up),
        error_ports=sum(1 for p in ports if (p.errors_in or 0) + (p.errors_out or 0) > 0),
        busiest_uplink=None,
        ports=ports,
    )
    card.busiest_uplink = _uplink_load(card)
    return card


def _inferred(
    switches: list[Device], live: dict[int, SwitchLive], index: dict, names: set[str]
) -> list[InferredSwitchOut]:
    """A port with more than UPLINK_MAC_LIMIT MACs, no LLDP neighbour and no known switch/firewall MAC behind it."""
    out: list[InferredSwitchOut] = []
    for sw in switches:
        sl = live.get(sw.id)
        if sl is None:
            continue
        for m in match_ports(sl, index, names):
            if len(m.macs) > UPLINK_MAC_LIMIT and not m.port.neighbor and not m.port.neighbor_is_switch:
                known = {index[x].id for x in m.macs if x in index}
                infra = any(index[x].type in ("switch", "firewall") for x in m.macs if x in index)
                if infra:
                    continue
                out.append(
                    InferredSwitchOut(
                        via_switch_id=sw.id,
                        via_switch_name=sw.hostname,
                        via_port=m.port.name,
                        mac_count=len(m.macs),
                        devices_known=len(known),
                    )
                )
    return out


def _router_card(fw: Firewall, fl: FirewallLive | None, gw_for: dict[str, list[str]]) -> NetRouterOut:
    o = firewall_out(fw, fl)
    return NetRouterOut(
        id=o.id,
        name=o.name,
        ip=o.mgmt_ip,
        brand=o.brand,
        model=o.model,
        firmware=o.firmware,
        online=o.online,
        health=o.health,
        uptime_seconds=o.uptime_seconds,
        cpu_pct=o.cpu_pct,
        mem_pct=o.mem_pct,
        wan_up=sum(1 for w in o.wan if w.state == "up"),
        wan_total=len(o.wan),
        gateway_for=gw_for.get(o.mgmt_ip, []),
    )


def _norm_ip(value: str | None) -> str | None:
    try:
        return str(ipaddress.ip_address((value or "").strip())) if value else None
    except ValueError:
        return None


def _ip_sort_key(value: str) -> tuple[int, int, str]:
    """IPv4 before IPv6, numeric inside each; anything that is not an address goes last (never a TypeError)."""
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return (9, 0, value)
    return (ip.version, int(ip), value)


def build(db: Session, provider: Provider, scope: Scope, can_see_firewalls: bool = True) -> NetDevicesOut:
    all_devices = list(
        db.scalars(select(Device).options(selectinload(Device.room)).where(Device.state != "retired")).all()
    )
    visible = [d for d in all_devices if d.state == "approved" and scope.sees_device(d)]
    switch_devs = [d for d in visible if d.type == "switch"]
    index = mac_index(all_devices)
    names = {d.hostname.strip().upper() for d in all_devices if d.type == "switch"}
    try:
        live = provider.switch_live(switch_devs, all_devices) if switch_devs else {}
    except Exception:  # noqa: BLE001 - live data must never break the page
        live = {}
    states = fleet_live(db, provider, switch_devs) if switch_devs else {}
    cards = [_switch_card(d, live.get(d.id), states.get(d.id, DeviceLive()), index, names, scope) for d in switch_devs]

    networks = [n for n in db.scalars(select(Network)).all() if _net_visible(scope, n)]
    gw_for: dict[str, list[str]] = {}
    for n in networks:
        if (gw := _norm_ip(n.gateway)) is not None:
            gw_for.setdefault(gw, []).append(n.cidr)

    fws = [f for f in db.scalars(select(Firewall).order_by(Firewall.id)).all() if scope.sees_branch(f.branch_id)]
    if not can_see_firewalls:
        fws = []
    lines = list(db.scalars(select(Line)).all())
    fl = provider.firewall_live(fws, lines) if fws else {}
    routers = [_router_card(f, fl.get(f.id), gw_for) for f in fws]

    known_ips = {str(ip) for d in all_devices for ip in device_ips(d)}
    known_ips |= {x for f in db.scalars(select(Firewall)).all() if (x := _norm_ip(f.mgmt_ip))}
    known_ips |= {x for ln in lines if (x := _norm_ip(ln.gateway_ip))}
    seen: Counter[str] = Counter()
    for d in visible:
        for g in device_gateways(d):
            seen[g] += 1
    nets_of = {g: c for g, c in gw_for.items()}
    for g in nets_of:
        seen.setdefault(g, 0)
    gateways = [
        GatewayNotAddedOut(ip=g, networks=nets_of.get(g, []), devices=n)
        for g, n in sorted(seen.items(), key=lambda kv: (-kv[1], *_ip_sort_key(kv[0])))
        if g not in known_ips
    ]

    inferred = _inferred(switch_devs, live, index, names)
    managed = [c for c in cards if c.managed]
    sw_up = sum(1 for c in cards if c.online == "online")
    sw_down = sum(1 for c in cards if c.online == "offline")
    return NetDevicesOut(
        summary=NetDevicesSummaryOut(
            switches_up=sw_up,
            switches_down=sw_down,
            routers_up=sum(1 for r in routers if r.online == "online"),
            routers_down=sum(1 for r in routers if r.online == "offline"),
            ports_with_errors=sum(c.error_ports for c in managed),
            unmanaged=sum(1 for c in cards if not c.managed) + len(inferred),
        ),
        switches=cards,
        routers=routers,
        inferred=inferred,
        gateways_not_added=gateways,
        has_snmp_data=bool(managed),
        as_of=utcnow(),
    )


def _net_visible(scope: Scope, n: Network) -> bool:
    if scope.all:
        return True
    if n.room_id is not None and n.room_id in scope.room_ids:
        return True
    return scope.sees_branch(n.branch_id) if n.branch_id is not None else False
