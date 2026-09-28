"""Network purpose and "is internet expected on this device?".

A stock-broking office runs a trading LAN (exchange lines, no gateway, no internet on purpose). A PC or
server that sits only on such a network reports `lan_only` all day, and that is normal, not a fault.

Purposes (Network.purpose):
- trading:    exchange / trading LAN. No internet expected.
- internet:   a network whose job is internet access (e.g. a broadband LAN).
- office:     a normal office LAN. Internet expected. Default for networks that existed before purposes.
- branch:     a branch office LAN. Internet expected.
- management: switch / firewall management network. Internet expected (it only matters for agents).
- unknown:    not set yet (e.g. a network added from agent data). Treated like office.

internet_expected(device) is False only when the device has an address in a `trading` network and **every**
other address (primary_ip + orbit.ips) is in a trading or `management` network. Management NICs are neutral:
they carry no user traffic, so a rack server with a trading NIC and an iLO/management NIC is still a trading
device. A device on the trading LAN and an office/internet LAN (like the dev PC, 192.168.72.x +
192.168.5.x) still expects internet. IPv6 addresses count only when they fall inside a known network (agents
list global/ULA IPv6 addresses the office never planned), and link-local / loopback addresses never count.
A device with no usable address expects internet (the safe default: warn).
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Device, Network

PURPOSES = ("trading", "internet", "office", "branch", "management", "unknown")
NO_INTERNET_PURPOSES = frozenset({"trading"})
NEUTRAL_PURPOSES = frozenset({"management"})
DEFAULT_PURPOSE = "office"
AGENT_DEFAULT_PURPOSE = "unknown"

IpAddr = ipaddress.IPv4Address | ipaddress.IPv6Address
IpNet = ipaddress.IPv4Network | ipaddress.IPv6Network


def device_ips(d: Device) -> list[IpAddr]:
    """All distinct addresses of a device: primary_ip plus every orbit.ips entry (unparseable ones skipped)."""
    raw = {d.primary_ip} | {str(i.get("ip")) for i in (d.ips or []) if isinstance(i, dict)}
    out: list[IpAddr] = []
    for ip in raw:
        if not ip:
            continue
        try:
            out.append(ipaddress.ip_address(ip.split("%", 1)[0]))
        except ValueError:
            continue
    return out


def in_network(d: Device, net: IpNet) -> bool:
    """True when any of the device's addresses (primary_ip or any orbit.ips entry) lies in `net`. One rule for the
    Networks page's device counts and the device list's `network=` filter behind them."""
    return any(ip.version == net.version and ip in net for ip in device_ips(d))


@dataclass
class NetIndex:
    """Known networks, most specific first, so an address maps to its smallest containing network."""

    nets: list[tuple[IpNet, str]] = field(default_factory=list)

    @classmethod
    def from_networks(cls, networks: Iterable[Network]) -> NetIndex:
        nets: list[tuple[IpNet, str]] = []
        for n in networks:
            try:
                net = ipaddress.ip_network(n.cidr, strict=False)
            except ValueError:
                continue
            nets.append((net, n.purpose or DEFAULT_PURPOSE))
        nets.sort(key=lambda x: -x[0].prefixlen)
        return cls(nets)

    def purpose_of(self, ip: IpAddr) -> str | None:
        for net, purpose in self.nets:
            if ip.version == net.version and ip in net:
                return purpose
        return None


def load_index(db: Session) -> NetIndex:
    return NetIndex.from_networks(db.scalars(select(Network)).all())


def internet_expected(d: Device, index: NetIndex) -> bool:
    if not index.nets:
        return True
    trading = False
    for ip in device_ips(d):
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            continue
        purpose = index.purpose_of(ip)
        if ip.version == 6 and purpose is None:
            continue  # unplanned IPv6 address: ignore
        if purpose in NEUTRAL_PURPOSES:
            continue
        if purpose not in NO_INTERNET_PURPOSES:
            return True
        trading = True
    return not trading  # no trading address (or none usable): expect internet (warn rather than hide)


def expected_map(db: Session, devices: Iterable[Device]) -> dict[int, bool]:
    index = load_index(db)
    return {d.id: internet_expected(d, index) for d in devices}


def effective_internet(internet: str, expected: bool) -> str:
    """The value used for counts and filters: `lan_only_expected` when LAN only is normal here."""
    return "lan_only_expected" if internet == "lan_only" and not expected else internet
