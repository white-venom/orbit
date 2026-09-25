"""Managed switch ports (req 20): join the provider's port table with Orbit's inventory.

A port's learned MACs (BRIDGE-MIB / Q-BRIDGE-MIB forwarding table) are matched against the MACs
every device reports in `ips` (from orbit.ips, or the manual/scan entry). A port that carries more
than UPLINK_MAC_LIMIT MACs, or whose LLDP neighbour is a switch, is an uplink: many devices sit
behind it, so no single device is "connected" there.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .models import Device
from .providers.base import Provider, SwitchLive, SwitchPortLive
from .schemas import DeviceRefOut, SwitchOut, SwitchPortOut, SwitchPortRefOut
from .scope import Scope

UPLINK_MAC_LIMIT = 3
# Devices whose MAC on a port means "another network box is behind this port".
INFRA_TYPES = {"switch", "firewall"}

_HEX = re.compile(r"[^0-9A-Fa-f]")


def norm_mac(value: Any) -> str | None:
    """'10-ff-e0-06-9e-85', '10:FF:E0:06:9E:85', '10ff.e006.9e85' -> '10:FF:E0:06:9E:85'.
    Empty, all-zero and broadcast addresses give None."""
    text = _HEX.sub("", str(value or ""))
    if len(text) != 12:
        return None
    text = text.upper()
    if text in ("000000000000", "FFFFFFFFFFFF"):
        return None
    return ":".join(text[i : i + 2] for i in range(0, 12, 2))


def device_macs(d: Device) -> list[str]:
    out: list[str] = []
    for entry in d.ips or []:
        if isinstance(entry, dict) and (mac := norm_mac(entry.get("mac"))) and mac not in out:
            out.append(mac)
    return out


def mac_index(devices: list[Device]) -> dict[str, Device]:
    """MAC -> device. Approved devices win over pending ones; retired devices are ignored."""
    out: dict[str, Device] = {}
    order = {"approved": 0, "pending": 1}
    for d in sorted(devices, key=lambda x: (order.get(x.state, 2), x.id)):
        if d.state == "retired":
            continue
        for mac in device_macs(d):
            out.setdefault(mac, d)
    return out


@dataclass
class MatchedPort:
    port: SwitchPortLive
    macs: list[str]
    uplink: bool
    device: Device | None


def match_ports(live: SwitchLive, index: dict[str, Device], switch_names: set[str]) -> list[MatchedPort]:
    out: list[MatchedPort] = []
    for p in sorted(live.ports, key=lambda x: x.index):
        macs = list(dict.fromkeys(m for m in (norm_mac(x) for x in p.macs) if m))
        devices = [index[m] for m in macs if m in index]
        uplink = (
            len(macs) > UPLINK_MAC_LIMIT
            or p.neighbor_is_switch
            or (p.neighbor is not None and p.neighbor.strip().upper() in switch_names)
            or any(d.type in INFRA_TYPES for d in devices)
        )
        out.append(MatchedPort(p, macs, uplink, None if uplink or not devices else devices[0]))
    return out


def _port_out(m: MatchedPort, visible: Any) -> SwitchPortOut:
    p = m.port
    dev = m.device if m.device is not None and visible(m.device) else None
    return SwitchPortOut(
        index=p.index,
        name=p.name,
        alias=p.alias,
        admin_up=p.admin_up,
        oper_up=p.oper_up,
        speed_mbps=p.speed_mbps,
        rx_bps=p.rx_bps,
        tx_bps=p.tx_bps,
        errors_in=p.errors_in,
        errors_out=p.errors_out,
        macs=m.macs,
        uplink=m.uplink,
        neighbor=p.neighbor,
        connected_device=DeviceRefOut(id=dev.id, hostname=dev.hostname) if dev else None,
    )


def switch_out(live: SwitchLive, index: dict[str, Device], switch_names: set[str], visible: Any) -> SwitchOut:
    return SwitchOut(
        model=live.model,
        uptime_seconds=live.uptime_seconds,
        ports=[_port_out(m, visible) for m in match_ports(live, index, switch_names)],
    )


def _switches(db: Session) -> list[Device]:
    return list(
        db.scalars(select(Device).where(Device.type == "switch", Device.state == "approved").order_by(Device.id)).all()
    )


def switch_info(
    db: Session, provider: Provider, scope: Scope, d: Device
) -> tuple[SwitchOut | None, SwitchPortRefOut | None]:
    """(`switch` for a switch's detail, `connected_switch_port` for any other device)."""
    if d.state == "retired":
        return None, None
    switches = _switches(db)
    if d.type == "switch":
        switches = [d]
    elif not switches or not device_macs(d):
        return None, None
    known = list(db.scalars(select(Device).options(selectinload(Device.room)).where(Device.state != "retired")).all())
    try:
        live = provider.switch_live(switches, known)
    except Exception:  # noqa: BLE001 - live data must never break the detail page
        return None, None
    index = mac_index(known)
    names = {s.hostname.strip().upper() for s in known if s.type == "switch"}
    if d.type == "switch":
        sl = live.get(d.id)
        return (switch_out(sl, index, names, scope.sees_device) if sl else None), None
    for sw in switches:
        sl = live.get(sw.id)
        if sl is None or not scope.sees_device(sw):
            continue
        for m in match_ports(sl, index, names):
            if m.device is not None and m.device.id == d.id:
                return None, SwitchPortRefOut(switch_id=sw.id, switch_name=sw.hostname, port_name=m.port.name)
    return None, None
