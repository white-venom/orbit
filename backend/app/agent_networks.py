"""Networks seen by agents: every IPv4 subnet an agent device reports (orbit.ips) gets a Network row.

Runs after each Zabbix host sync and once after the demo seed. Rules:

- Only devices with the Orbit agent (`discovered_by == "agent"`, not retired) count.
- Only usable IPv4 LAN addresses: private ranges, prefix /8 to /30. Skipped: loopback, link-local / APIPA
  (169.254.x.x), multicast, reserved, public and CGNAT addresses, and VPN / virtual adapters (by the
  interface name or description: VPN, TAP, WireGuard, FortiClient, Hyper-V "Default Switch", WSL,
  VirtualBox / VMware host-only, Bluetooth...), and a lab VM's VirtualBox NAT card (10.0.2.x/24, gateway 10.0.2.2).
- A subnet already covered by a known network of the same size or larger is left alone, so an admin's
  broad network (e.g. 10.0.0.0/8 "trading") is never split by more specific "Not set" rows.
- New rows: `source: "agent"`, `purpose: "unknown"` (the admin sets it on the Networks page), `gateway` =
  the gateway most devices report for it, `branch_id` = the branch of the devices on it when they all
  (the ones with a room) are in one branch, else null.
- Existing rows are never overwritten: name, purpose, branch and VLAN belong to the admin. The sync only
  fills an empty gateway, and an empty branch of an agent row the admin never edited.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from .models import AuditLog, Device, Network, Room
from .net_purpose import AGENT_DEFAULT_PURPOSE

log = logging.getLogger("orbit.agent_networks")

MIN_PREFIX = 8
MAX_PREFIX = 30
# Interface names / descriptions of VPN clients and host-only virtual switches: not office subnets.
VIRTUAL_ADAPTER_RE = re.compile(
    r"\b(vpn|tap|tun|wireguard|wg\d*|openvpn|forti\w*|sophos|anyconnect|globalprotect|pangp|zerotier|tailscale|"
    r"hamachi|nordlynx|ppp|wan miniport|host-only|default switch|wsl|vmnet\d*|vmware network adapter|npcap|"
    r"bluetooth)\b",
    re.IGNORECASE,
)


@dataclass
class _Seen:
    net: ipaddress.IPv4Network
    device_ids: set[int] = field(default_factory=set)
    branch_ids: set[int] = field(default_factory=set)
    gateways: Counter[str] = field(default_factory=Counter)


def is_virtual_adapter(entry: dict[str, Any]) -> bool:
    text = f"{entry.get('interface') or ''} {entry.get('description') or ''}"
    return bool(VIRTUAL_ADAPTER_RE.search(text))


# VirtualBox NAT: a VM's card gets 10.0.2.x/24 with the gateway 10.0.2.2 (the NAT engine). That is the lab VM's
# private NAT, not an office network: no Network row, and its neighbours (10.0.2.2, 10.0.2.3) are no unknown devices.
VBOX_NAT_NET = ipaddress.ip_network("10.0.2.0/24")
VBOX_NAT_GATEWAY = "10.0.2.2"


def is_vbox_nat(entry: Any) -> bool:
    """One orbit.ips entry of a VirtualBox VM behind NAT (10.0.2.x/24 with the gateway 10.0.2.2)."""
    if not isinstance(entry, dict) or str(entry.get("gateway") or "").strip() != VBOX_NAT_GATEWAY:
        return False
    try:
        return ipaddress.ip_address(str(entry.get("ip") or "").split("%", 1)[0]) in VBOX_NAT_NET
    except ValueError:
        return False


def vbox_nat_networks(ips: Any) -> list[ipaddress.IPv4Network]:
    """The VirtualBox NAT subnet when one of a device's cards (orbit.ips) sits behind VirtualBox NAT, else []."""
    return [VBOX_NAT_NET] if isinstance(ips, list) and any(is_vbox_nat(e) for e in ips) else []  # type: ignore[list-item]


def subnet_of(entry: Any) -> ipaddress.IPv4Network | None:
    """The office subnet of one orbit.ips entry, or None when it doesn't describe one."""
    if not isinstance(entry, dict) or is_virtual_adapter(entry) or is_vbox_nat(entry):
        return None
    try:
        ip = ipaddress.ip_address(str(entry.get("ip") or "").split("%", 1)[0])
        prefix = int(entry.get("prefix") or 0)
    except (TypeError, ValueError):
        return None
    if ip.version != 4 or not MIN_PREFIX <= prefix <= MAX_PREFIX:
        return None
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return None
    if not ip.is_private:  # public, CGNAT (100.64/10, Tailscale) and documentation ranges
        return None
    return ipaddress.ip_network(f"{ip}/{prefix}", strict=False)  # type: ignore[return-value]


def _gateway_in(entry: dict[str, Any], net: ipaddress.IPv4Network) -> str | None:
    try:
        gw = ipaddress.ip_address(str(entry.get("gateway") or ""))
    except ValueError:
        return None
    return str(gw) if gw.version == 4 and gw in net else None


def _covered(net: ipaddress.IPv4Network, known: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    return any(k.version == 4 and k.prefixlen <= net.prefixlen and net.subnet_of(k) for k in known)  # type: ignore[arg-type]


def ensure_agent_networks(db: Session) -> int:
    """Create missing agent networks (see the module doc). Flushes, does not commit. Returns how many were made."""
    devices = db.scalars(
        select(Device)
        .options(joinedload(Device.room).joinedload(Room.branch))
        .where(Device.discovered_by == "agent", Device.state != "retired")
    ).unique()
    seen: dict[str, _Seen] = {}
    for d in devices:
        branch = d.room.branch_id if d.room is not None else None
        for entry in d.ips or []:
            net = subnet_of(entry)
            if net is None:
                continue
            s = seen.setdefault(str(net), _Seen(net))
            s.device_ids.add(d.id)
            if branch is not None:
                s.branch_ids.add(branch)
            gw = _gateway_in(entry, net)
            if gw:
                s.gateways[gw] += 1
    if not seen:
        return 0

    rows = list(db.scalars(select(Network)).all())
    by_cidr = {n.cidr: n for n in rows}
    known: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for n in rows:
        try:
            known.append(ipaddress.ip_network(n.cidr, strict=False))
        except ValueError:
            continue
    edited = set(
        db.scalars(
            select(AuditLog.target_id).where(AuditLog.action == "network.update", AuditLog.target_type == "network")
        ).all()
    )

    created = 0
    for cidr, s in sorted(seen.items(), key=lambda x: (int(x[1].net.network_address), x[1].net.prefixlen)):
        gateway = s.gateways.most_common(1)[0][0] if s.gateways else None
        branch_id = next(iter(s.branch_ids)) if len(s.branch_ids) == 1 else None
        row = by_cidr.get(cidr)
        if row is not None:
            if row.gateway is None and gateway:
                row.gateway = gateway
            if row.source == "agent" and row.branch_id is None and branch_id is not None and row.id not in edited:
                row.branch_id = branch_id
            continue
        if _covered(s.net, known):
            continue
        n = Network(
            cidr=cidr,
            name=None,
            source="agent",
            purpose=AGENT_DEFAULT_PURPOSE,
            branch_id=branch_id,
            gateway=gateway,
        )
        db.add(n)
        by_cidr[cidr] = n
        known.append(s.net)
        created += 1
    db.flush()
    if created:
        log.info("agent networks: %s new subnet(s) seen by agents", created)
    return created
