"""Wake-on-LAN: can Orbit wake a PC it put to sleep, who sends the wake-up, and "Fix wake settings" (queue item T10).

Why a PC put to sleep from the portal may not wake from it (each is a check below, with the fix):
- The Orbit server is a VM behind NAT: it can't put a magic packet on an office LAN. The packet must come from a PC on
  the sleeping PC's own network. MeshCentral asks its online agents there (MeshApi.wake), and Orbit also asks up to
  MAX_SENDERS online Orbit PCs in the same subnet to broadcast it (UDP 9 and 7, to the subnet broadcast and
  255.255.255.255) through the normal script path. No other Orbit PC in that subnet = nothing can wake it.
- The PC's wired card must have "Wake on Magic Packet" on and be allowed to wake the computer ("wake armed").
- Wi-Fi can't take a magic packet while the PC sleeps; Modern Standby (S0 low power idle) PCs often switch the card off.
- "Hibernate after" in the power plan moves a sleeping PC into hibernate, where many cards only wake it with "Shutdown
  Wake-On-LAN" on.
- The BIOS can switch wake-on-LAN off (ErP / deep sleep); Orbit can't see BIOS settings.
- MeshCentral may still show a PC as online for a few minutes after it went to sleep; Wake used to answer "Already on"
  then (power.PowerCheck now ignores that right after a sleep or shutdown).

The PC's side comes from the agent's orbit.power item (agent/collectors/power.ps1), cleaned by clean() into
Device.hardware["wake"] by the Zabbix sync (providers/zabbix.py map_inventory). readiness() gives "Can be woken":
yes / no / unknown with the plain reason, the fix and every check. Sleep asks for an extra confirm when it isn't
"yes" (routers/power.py); Wake sends through MeshCentral and the senders of wake_plan() and then watches for the PC
to come back (power.py).
"""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .linux import is_linux
from .models import Device, MeshNode, Room
from .timeutil import Ts, as_utc, parse_ts, utcnow

WakeState = Literal["yes", "no", "unknown"]
CheckState = Literal["ok", "bad", "unknown"]
WAKE_STATES: tuple[WakeState, ...] = ("yes", "no", "unknown")
# Devices that run the Orbit agent and can be switched (power.POWER_TYPES; repeated here to avoid an import cycle).
POWER_TYPES = ("pc", "rdp_client", "shared_pc", "server", "rdp_server")
# Servers and shared PCs are on most of the time: the best senders.
ALWAYS_ON_TYPES = ("server", "rdp_server", "shared_pc")
MAX_SENDERS = 3
MAX_MACS = 4
WAKE_CHUNK = 20  # PCs one sender script wakes (a bulk Wake sends one batch per sender group, not one script per PC)
REPORT_STALE = timedelta(hours=24)  # an older power report no longer proves the PC can be woken
ASLEEP_TOLERANCE = timedelta(minutes=2)  # the PC's last report may be a minute older than its sleep
WATCH_SECONDS = 180  # how long Orbit waits for a woken PC to come back online
SWITCH = ("on", "off", "not_supported", "unknown")
LINKS = ("ethernet", "wifi", "none")
SLEEP_KINDS = ("sleep", "hibernate", "modern_standby")
MAC_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")

MAGIC_LABEL = "'Wake on Magic Packet'"
ARMED_LABEL = "'Allow this device to wake the computer'"
NO_DATA = (
    "Orbit doesn't know yet: this PC's agent hasn't reported its wake settings (it needs the agent with the wake check)"
)
LINUX_TEXT = "Orbit can't check wake settings on Linux yet"
BIOS_NOTE = (
    "The PC's BIOS must allow wake-on-LAN too (often 'Wake on LAN' on and 'ErP' or 'Deep Sleep' off); "
    "Orbit can't see BIOS settings."
)


# ---- the agent's value -------------------------------------------------------------------------------------------


def _text(value: Any, limit: int) -> str | None:
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    t = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value)).strip()
    return t[:limit] or None


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _int(value: Any, lo: int, hi: int) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


def norm_mac(value: Any) -> str | None:
    """'aa-bb-cc-dd-ee-ff' / 'AABBCCDDEEFF' -> 'AA:BB:CC:DD:EE:FF'; None for anything else (or all zero / broadcast)."""
    if not isinstance(value, str):
        return None
    hexs = re.sub(r"[^0-9A-Fa-f]", "", value).upper()
    if len(hexs) != 12 or hexs in ("000000000000", "FFFFFFFFFFFF"):
        return None
    if int(hexs[:2], 16) & 1:  # multicast
        return None
    return ":".join(hexs[i : i + 2] for i in range(0, 12, 2))


def _ipv4(value: Any) -> str | None:
    try:
        ip = ipaddress.IPv4Address(str(value).strip())
    except (ValueError, TypeError):
        return None
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return None
    return str(ip)


def _when(raw: Any, kinds: tuple[str, ...] | None, key: str, limit: int = 120) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    at = parse_ts(_text(raw.get("at"), 40))
    if at is None:
        return None
    out: dict[str, Any] = {"at": at.strftime("%Y-%m-%dT%H:%M:%SZ")}
    if kinds is not None:
        v = raw.get(key)
        out[key] = v if v in kinds else "sleep"
    else:
        out[key] = _text(raw.get(key), limit)
    return out


def clean(raw: Any) -> dict[str, Any] | None:
    """One orbit.power value, checked and clipped, for Device.hardware["wake"]. None when it isn't the agent's shape."""
    if not isinstance(raw, dict) or "link" not in raw:
        return None
    wol = raw.get("wol") if isinstance(raw.get("wol"), dict) else {}
    sleep = raw.get("sleep") if isinstance(raw.get("sleep"), dict) else {}
    nic = raw.get("nic")
    nic_out = None
    if isinstance(nic, dict):
        prefix = _int(nic.get("prefix"), 0, 32)
        nic_out = {
            "name": _text(nic.get("name"), 64),
            "description": _text(nic.get("description"), 128),
            "mac": norm_mac(nic.get("mac")),
            "ip": _ipv4(nic.get("ip")),
            "prefix": prefix,
            "gateway": _ipv4(nic.get("gateway")),
            "speed_mbps": _int(nic.get("speed_mbps"), 0, 1_000_000),
        }
    errors = raw.get("errors")
    return {
        "link": raw.get("link") if raw.get("link") in LINKS else "none",
        "wired_present": raw.get("wired_present") is True,
        "nic": nic_out,
        "wol": {
            k: (wol.get(k) if wol.get(k) in SWITCH else "unknown") for k in ("magic", "shutdown", "modern_standby")
        },
        "wake_armed": _bool(raw.get("wake_armed")),
        "magic_only": _bool(raw.get("magic_only")),
        "sleep": {
            "s3": _bool(sleep.get("s3")),
            "s0_low_power_idle": _bool(sleep.get("s0_low_power_idle")),
            "hibernate": _bool(sleep.get("hibernate")),
            "hybrid_sleep": _bool(sleep.get("hybrid_sleep")),
            "hibernate_after_s": _int(sleep.get("hibernate_after_s"), 0, 10 * 365 * 86400),
        },
        "fast_startup": _bool(raw.get("fast_startup")),
        "last_sleep": _when(raw.get("last_sleep"), SLEEP_KINDS, "state"),
        "last_wake": _when(raw.get("last_wake"), None, "source"),
        "errors": [t for e in (errors if isinstance(errors, list) else [])[:8] if (t := _text(e, 160))],
    }


def wake_data(d: Device) -> dict[str, Any] | None:
    hw = d.hardware if isinstance(d.hardware, dict) else {}
    w = hw.get("wake")
    return w if isinstance(w, dict) else None


def slept_after_last_sign(d: Device) -> bool:
    """The agent's latest power report says the PC went to sleep / hibernate and hasn't woken since: its last sleep is
    newer than its last wake and than the monitoring agent's last sign of life (a PC that fell asleep by itself, or
    that someone else put to sleep, while MeshCentral still shows it online)."""
    w = wake_data(d) or {}
    sleep = parse_ts((w.get("last_sleep") or {}).get("at")) if isinstance(w.get("last_sleep"), dict) else None
    if sleep is None:
        return False
    sleep = as_utc(sleep)
    woke = parse_ts((w.get("last_wake") or {}).get("at")) if isinstance(w.get("last_wake"), dict) else None
    if woke is not None and as_utc(woke) >= sleep:
        return False
    return not (d.last_seen_at is not None and as_utc(d.last_seen_at) > sleep + ASLEEP_TOLERANCE)


# ---- the networks ------------------------------------------------------------------------------------------------


def _net_of(ip: Any, prefix: Any) -> ipaddress.IPv4Network | None:
    """The IPv4 network of an address (prefixes 8..30 only: /31 and /32 have no broadcast to send to)."""
    addr = _ipv4(ip)
    p = _int(prefix, 0, 32)
    if addr is None or p is None or not 8 <= p <= 30:
        return None
    return ipaddress.IPv4Interface(f"{addr}/{p}").network


def _addresses(d: Any) -> list[tuple[ipaddress.IPv4Address, int | None, bool]]:
    """(address, prefix, has a gateway) of a device's IPv4 entries (orbit.ips), gateway first."""
    out: list[tuple[ipaddress.IPv4Address, int | None, bool]] = []
    for e in d.ips or []:
        if not isinstance(e, dict):
            continue
        ip = _ipv4(e.get("ip"))
        if ip is None:
            continue
        out.append((ipaddress.IPv4Address(ip), _int(e.get("prefix"), 0, 32), bool(e.get("gateway"))))
    out.sort(key=lambda x: not x[2])
    return out


def target_network(d: Device) -> ipaddress.IPv4Network | None:
    """The network the PC's wake-up must be sent on: its wired LAN card's (orbit.power), else its first address with
    a gateway (orbit.ips)."""
    w = wake_data(d)
    nic = (w or {}).get("nic") or {}
    net = _net_of(nic.get("ip"), nic.get("prefix"))
    if net is not None:
        return net
    for ip, prefix, _gw in _addresses(d):
        net = _net_of(str(ip), prefix)
        if net is not None:
            return net
    return None


def target_macs(d: Device, net: ipaddress.IPv4Network | None) -> list[str]:
    """The MACs to wake: the wired LAN card's first, then the cards with an address in that network."""
    out: list[str] = []
    w = wake_data(d)
    first = norm_mac(((w or {}).get("nic") or {}).get("mac"))
    if first:
        out.append(first)
    for e in d.ips or []:
        if not isinstance(e, dict):
            continue
        mac = norm_mac(e.get("mac"))
        ip = _ipv4(e.get("ip"))
        if mac is None or mac in out or ip is None:
            continue
        if net is not None and ipaddress.IPv4Address(ip) not in net:
            continue
        if re.search(
            r"wi-?fi|wireless|802\.11|wlan|virtual|vpn|hyper-v|bluetooth",
            f"{e.get('interface')} {e.get('description')}",
            re.I,
        ):
            continue
        out.append(mac)
    return out[:MAX_MACS]


@dataclass
class Peer:
    device_id: int
    hostname: str
    node_id: str
    type: str
    addresses: list[ipaddress.IPv4Address]
    online: bool
    branch_id: int | None = None

    def address_in(self, net: ipaddress.IPv4Network) -> str | None:
        for a in self.addresses:
            if a in net:
                return str(a)
        return None


class PeerIndex:
    """The approved Windows PCs and servers with the Orbit agent and a remote-control link, with their IPv4 addresses,
    branch and MeshCentral's online state: who can send a wake-up on which network. Read once per request."""

    def __init__(self, db: Session) -> None:
        rows = db.execute(
            select(
                Device.id, Device.hostname, Device.type, Device.mesh_node_id, Device.ips, Device.os, Device.room_id
            ).where(
                Device.state == "approved",
                Device.discovered_by == "agent",
                Device.mesh_node_id.is_not(None),
                Device.type.in_(POWER_TYPES),
            )
        ).all()
        self.branch_of_room: dict[int, int] = {
            int(rid): int(bid) for rid, bid in db.execute(select(Room.id, Room.branch_id))
        }
        nodes = [r.mesh_node_id for r in rows]
        online: dict[str, bool] = {}
        for i in range(0, len(nodes), 500):
            for node_id, is_on in db.execute(
                select(MeshNode.node_id, MeshNode.online).where(MeshNode.node_id.in_(nodes[i : i + 500]))
            ):
                online[node_id] = bool(is_on)
        self.peers: list[Peer] = []
        for r in rows:
            holder = SimpleNamespace(ips=r.ips, os=r.os)
            if is_linux(holder):  # Orbit's sender script is PowerShell (MeshCentral's own wake still uses Linux agents)
                continue
            addresses = [ip for ip, _p, _g in _addresses(holder)]
            if addresses:
                node = str(r.mesh_node_id)
                branch = self.branch_of_room.get(r.room_id) if r.room_id is not None else None
                self.peers.append(Peer(r.id, r.hostname, node, r.type, addresses, online.get(node, False), branch))

    def branch_of(self, d: Device) -> int | None:
        return self.branch_of_room.get(d.room_id) if d.room_id is not None else None

    def in_network(
        self, net: ipaddress.IPv4Network, exclude_id: int | None = None, branch_id: int | None = None
    ) -> list[Peer]:
        """The peers with an address in that network, the always-on kinds first. Branches often use the same private
        ranges (192.168.1.0/24 in two offices are two LANs): with the PC's branch known, a peer placed in another
        branch never counts."""
        found = [
            p
            for p in self.peers
            if p.device_id != exclude_id
            and p.address_in(net) is not None
            and (branch_id is None or p.branch_id is None or p.branch_id == branch_id)
        ]
        found.sort(key=lambda p: (p.branch_id != branch_id, p.type not in ALWAYS_ON_TYPES, p.hostname.lower()))
        return found

    def peers_of(self, d: Device, net: ipaddress.IPv4Network | None) -> list[Peer]:
        return self.in_network(net, exclude_id=d.id, branch_id=self.branch_of(d)) if net is not None else []


# ---- "Can be woken" ----------------------------------------------------------------------------------------------


class WakeCheckOut(BaseModel):
    key: str  # cable | magic | armed | sleep | hibernate | senders
    label: str
    state: CheckState
    text: str


class WakeEventOut(BaseModel):
    at: Ts
    state: str | None = None  # last sleep: sleep | hibernate | modern_standby
    source: str | None = None  # last wake: what woke it ("Power Button", the network card…)


class WakeReadinessOut(BaseModel):
    """Can Orbit wake this PC again after it was put to sleep (docs/api-contract.md "Power", wake readiness)."""

    state: WakeState
    reason: str  # one plain sentence: why (the first problem), or why it should work
    fix: str | None = None  # what to do about it
    fixable: bool = False  # "Fix wake settings" can change what is wrong (card setting, wake armed, hibernate after)
    checks: list[WakeCheckOut] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    network: str | None = None  # the PC's LAN, e.g. "192.168.5.0/24"
    mac: str | None = None
    card: str | None = None  # the wired card's description
    senders: int = 0  # other Orbit PCs (Windows, with a remote-control link) in that network
    senders_online: int = 0  # …of them on now
    last_sleep: WakeEventOut | None = None
    last_wake: WakeEventOut | None = None
    hibernate_after_s: int | None = None
    fast_startup: bool | None = None
    as_of: Ts | None = None  # when the agent last reported it (null = no report)


@dataclass
class _Check:
    key: str
    label: str
    state: CheckState
    text: str
    fix: str | None = None
    fixable: bool = False


def _duration(seconds: int) -> str:
    if seconds % 3600 == 0 and seconds >= 3600:
        h = seconds // 3600
        return f"{h} hour" + ("s" if h != 1 else "")
    m = max(1, round(seconds / 60))
    return f"{m} minute" + ("s" if m != 1 else "")


def _checks(w: dict[str, Any], net: ipaddress.IPv4Network | None, peers: list[Peer]) -> list[_Check]:
    nic = w.get("nic") or {}
    card = nic.get("description") or nic.get("name") or "the network card"
    wol = w.get("wol") or {}
    sleep = w.get("sleep") or {}
    out: list[_Check] = []

    link = w.get("link")
    if link == "ethernet":
        out.append(_Check("cable", "Network cable", "ok", f"Connected by cable ({nic.get('name') or card})"))
    elif link == "wifi":
        out.append(
            _Check(
                "cable",
                "Network cable",
                "bad",
                "The PC is on Wi-Fi: a sleeping PC can't take the wake-up over Wi-Fi",
                "Connect a network cable to the PC (Wi-Fi can't wake it)",
            )
        )
    else:
        out.append(_Check("cable", "Network cable", "unknown", "No connected network card was reported"))

    if link == "ethernet":
        magic = wol.get("magic")
        if magic == "on":
            out.append(_Check("magic", MAGIC_LABEL, "ok", f"On ({card})"))
        elif magic == "off":
            out.append(
                _Check(
                    "magic",
                    MAGIC_LABEL,
                    "bad",
                    f"{MAGIC_LABEL} is off on {card}",
                    "Use 'Fix wake settings', or turn it on in the network card's Advanced settings",
                    fixable=True,
                )
            )
        elif magic == "not_supported":
            out.append(
                _Check(
                    "magic",
                    MAGIC_LABEL,
                    "unknown",
                    f"The driver of {card} shows no {MAGIC_LABEL} setting",
                    "Install the card maker's network driver, then check again",
                )
            )
        else:
            out.append(_Check("magic", MAGIC_LABEL, "unknown", f"{MAGIC_LABEL} could not be read"))

        armed = w.get("wake_armed")
        if armed is True:
            out.append(_Check("armed", ARMED_LABEL, "ok", "On"))
        elif armed is False:
            out.append(
                _Check(
                    "armed",
                    ARMED_LABEL,
                    "bad",
                    f"{ARMED_LABEL} is off for {card}",
                    "Use 'Fix wake settings', or tick it on the card's Power Management tab in Device Manager",
                    fixable=True,
                )
            )
        else:
            out.append(_Check("armed", ARMED_LABEL, "unknown", f"{ARMED_LABEL} could not be read"))

    s3, s0 = sleep.get("s3"), sleep.get("s0_low_power_idle")
    if s3 is True:
        out.append(_Check("sleep", "Sleep type", "ok", "Classic sleep (S3)"))
    elif s0 is True:
        ms_on = wol.get("modern_standby") == "on"
        out.append(
            _Check(
                "sleep",
                "Sleep type",
                "unknown",
                "Modern Standby (S0 low power idle): many such PCs switch the network card off while asleep"
                + (" (its card has wake in Modern Standby on)" if ms_on else ""),
                "Test a wake-up once; if it doesn't work, don't put this PC to sleep from Orbit "
                "(shut it down or leave it on)",
            )
        )
    elif s3 is False and s0 is False:
        out.append(
            _Check(
                "sleep",
                "Sleep type",
                "unknown",
                "Windows offers no sleep state on this PC "
                "(Sleep may do nothing, or the firmware or a hypervisor blocks it)",
            )
        )
    else:
        out.append(_Check("sleep", "Sleep type", "unknown", "The sleep states could not be read"))

    after = sleep.get("hibernate_after_s")
    if sleep.get("hibernate") is True and isinstance(after, int) and after > 0:
        if wol.get("shutdown") == "on":
            out.append(
                _Check(
                    "hibernate",
                    "Hibernate after sleep",
                    "ok",
                    f"Hibernates after {_duration(after)} of sleep; the card's shutdown wake-on-LAN is on",
                )
            )
        else:
            out.append(
                _Check(
                    "hibernate",
                    "Hibernate after sleep",
                    "unknown",
                    f"After {_duration(after)} of sleep Windows moves it to hibernate, "
                    "and the card may not wake it from there",
                    "Use 'Fix wake settings' (it sets 'Hibernate after' to Never), or change it in the power plan",
                    fixable=True,
                )
            )
    elif sleep.get("hibernate") is not None or after is not None:
        out.append(_Check("hibernate", "Hibernate after sleep", "ok", "Stays in sleep (no hibernate after sleep)"))

    if net is None:
        out.append(
            _Check("senders", "Other Orbit PCs on its network", "unknown", "Orbit doesn't know this PC's network")
        )
    elif not peers:
        out.append(
            _Check(
                "senders",
                "Other Orbit PCs on its network",
                "bad",
                f"No other PC with the Orbit agent is on its network ({net}): nothing there can send the wake-up "
                "(the Orbit server can't reach that network itself)",
                "Install the Orbit agent on another PC in that network that stays on (a server or shared PC is best)",
            )
        )
    else:
        on = sum(1 for p in peers if p.online)
        n = len(peers)
        out.append(
            _Check(
                "senders",
                "Other Orbit PCs on its network",
                "ok",
                f"{n} other Orbit PC{'s' if n != 1 else ''} in {net} can send the wake-up ({on} on now)",
            )
        )
    return out


def _event(raw: Any, key: str) -> WakeEventOut | None:
    if not isinstance(raw, dict):
        return None
    at = parse_ts(raw.get("at"))
    if at is None:
        return None
    return WakeEventOut(at=at, **{key: raw.get(key)})


def applies(d: Device) -> bool:
    """Wake readiness is shown for approved or pending PCs and servers with the Orbit agent."""
    return d.type in POWER_TYPES and (d.discovered_by or "agent") == "agent" and d.state != "retired"


def readiness(d: Device, index: PeerIndex, now: datetime | None = None) -> WakeReadinessOut | None:
    """Can Orbit wake this PC again: yes / no / unknown, the first problem as the reason, and every check. None for
    devices it doesn't apply to (switches, agentless PCs…). A "yes" from a power report older than 24 hours is
    "unknown"; a "yes" with no other Orbit PC online on its network right now stays "yes" but says so."""
    if not applies(d):
        return None
    net = target_network(d)
    peers = index.peers_of(d, net)
    senders, online = len(peers), sum(1 for p in peers if p.online)
    if is_linux(d):
        return WakeReadinessOut(
            state="unknown",
            reason=LINUX_TEXT,
            network=str(net) if net else None,
            senders=senders,
            senders_online=online,
        )
    w = wake_data(d)
    if w is None:
        return WakeReadinessOut(
            state="unknown",
            reason=NO_DATA,
            fix="Update the Orbit agent on this PC",
            network=str(net) if net else None,
            senders=senders,
            senders_online=online,
        )
    checks = _checks(w, net, peers)
    bad = [c for c in checks if c.state == "bad"]
    unknown = [c for c in checks if c.state == "unknown"]
    if bad:
        state: WakeState = "no"
        reason, fix = bad[0].text, bad[0].fix
    elif unknown:
        state = "unknown"
        reason, fix = unknown[0].text, unknown[0].fix
    else:
        state = "yes"
        plural = "s" if senders != 1 else ""
        reason = f"Wake on Magic Packet is on and {senders} other Orbit PC{plural} on its network can send the wake-up"
        fix = None
        as_of = parse_ts(w.get("as_of")) if isinstance(w.get("as_of"), str) else None
        if as_of is not None and (now or utcnow()) - as_utc(as_of) > REPORT_STALE:
            state = "unknown"
            reason = "Unknown (report is old): the PC's agent last reported its wake settings more than 24 hours ago"
            fix = "Check that the Orbit agent is running on this PC"
        elif online == 0:
            reason = (
                "Yes, but no other Orbit PC is online on its network right now: the wake-up has nobody to send it "
                "until one is on"
            )
            fix = "Switch on another Orbit PC in that network (a server or shared PC is best)"
    notes: list[str] = []
    if w.get("fast_startup") is True:
        notes.append("Fast Startup is on: after a Shut down, wake-on-LAN often fails (it doesn't affect Sleep).")
    if (w.get("sleep") or {}).get("hybrid_sleep") is True:
        notes.append("Hybrid sleep is on: the PC also saves its memory to disk when it sleeps.")
    notes.append(BIOS_NOTE)
    nic = w.get("nic") or {}
    return WakeReadinessOut(
        state=state,
        reason=reason,
        fix=fix,
        fixable=any(c.fixable and c.state != "ok" for c in checks),
        checks=[WakeCheckOut(key=c.key, label=c.label, state=c.state, text=c.text) for c in checks],
        notes=notes,
        network=str(net) if net else None,
        mac=nic.get("mac"),
        card=nic.get("description"),
        senders=senders,
        senders_online=online,
        last_sleep=_event(w.get("last_sleep"), "state"),
        last_wake=_event(w.get("last_wake"), "source"),
        hibernate_after_s=(w.get("sleep") or {}).get("hibernate_after_s"),
        fast_startup=w.get("fast_startup"),
        as_of=parse_ts(w.get("as_of")) if isinstance(w.get("as_of"), str) else None,
    )


def sleep_refusal(r: WakeReadinessOut) -> str:
    """The reason a Sleep without the extra confirm is refused (fits the 255-character reason column)."""
    head = "Orbit can't wake it again" if r.state == "no" else "Orbit may not be able to wake it again"
    tail = "; someone must press the power button. Confirm to put it to sleep anyway"
    room = 255 - len(head) - len(tail) - 3
    reason = r.reason if len(r.reason) <= room else r.reason[: room - 1] + "…"
    return f"{head} ({reason}){tail}"


# ---- who sends the wake-up ---------------------------------------------------------------------------------------


def _sender(p: Peer, net: ipaddress.IPv4Network | None) -> dict[str, Any]:
    return {"node_id": p.node_id, "hostname": p.hostname, "bind": p.address_in(net) if net is not None else None}


def wake_plans(devices: list[Device], index: PeerIndex) -> dict[int, dict[str, Any]]:
    """What a wake job needs for its PCs (stored in the job's params, so the handler needs no database): the PC's
    network, its MACs, where to send (the subnet broadcast and 255.255.255.255) and up to MAX_SENDERS online Orbit PCs
    there, each with its own address in that network (the packet then leaves through the right card).

    The senders are planned once per network (and branch), not per PC: the PCs of one network are split into groups of
    WAKE_CHUNK, each group is sent by one set of senders (taken in turn from the online peers, so a big Wake spreads
    over them), and the group's first PC carries the one script with every MAC of the group. The others only say
    "batched_with" that PC (so a sender runs one script per group, never one per PC)."""
    groups: dict[tuple[str | None, int | None], list[Device]] = {}
    for d in devices:
        net = target_network(d)
        groups.setdefault((str(net) if net is not None else None, index.branch_of(d)), []).append(d)
    plans: dict[int, dict[str, Any]] = {}
    for (net_key, branch), members in groups.items():
        net = ipaddress.IPv4Network(net_key) if net_key is not None else None
        member_ids = {m.id for m in members}
        peers = [p for p in index.in_network(net, branch_id=branch) if p.device_id not in member_ids] if net else []
        online = [p for p in peers if p.online]
        targets = [str(net.broadcast_address), "255.255.255.255"] if net is not None else ["255.255.255.255"]
        for ci, start in enumerate(range(0, len(members), WAKE_CHUNK)):
            chunk = members[start : start + WAKE_CHUNK]
            if len(online) <= MAX_SENDERS:
                picked = online
            else:
                first = (ci * MAX_SENDERS) % len(online)
                picked = [online[(first + k) % len(online)] for k in range(MAX_SENDERS)]
            senders = [_sender(p, net) for p in picked]
            own = {m.id: target_macs(m, net) for m in chunk}
            for m in chunk:
                plans[m.id] = {
                    "network": net_key,
                    "macs": own[m.id],
                    "targets": targets,
                    "senders": senders,
                    "others": len(peers),
                }
            if senders and len(chunk) > 1:
                lead = chunk[0]
                everyone = list(dict.fromkeys(mac for m in chunk for mac in own[m.id]))
                plans[lead.id]["macs"] = everyone
                plans[lead.id]["batch_size"] = len(chunk)
                for m in chunk[1:]:
                    plans[m.id]["senders"] = []
                    plans[m.id]["batched_with"] = lead.hostname
                    plans[m.id]["via"] = [s["hostname"] for s in senders]
    return plans


def wake_plan(d: Device, index: PeerIndex) -> dict[str, Any]:
    """The wake plan of one PC (wake_plans)."""
    return wake_plans([d], index)[d.id]


MAGIC_SCRIPT = r"""# Orbit: send the wake-on-LAN magic packet for another PC on this network (UDP 9 and 7, 3 times).
$macs = @(__MACS__)
$targets = @(__TARGETS__)
$bind = __BIND__
$sent = 0
$udp = $null
try {
    if ($bind) {
        $local = New-Object System.Net.IPEndPoint ([System.Net.IPAddress]::Parse($bind)), 0
        $udp = New-Object System.Net.Sockets.UdpClient $local
    }
} catch { $udp = $null }
if ($null -eq $udp) { $udp = New-Object System.Net.Sockets.UdpClient }
$udp.EnableBroadcast = $true
# SIO_UDP_CONNRESET off: an "unreachable" answer to one packet must not fail the next send.
try { [void]$udp.Client.IOControl(-1744830452, [byte[]](0, 0, 0, 0), $null) } catch { }
try {
    foreach ($round in 1..3) {
        foreach ($m in $macs) {
            $b = [byte[]]@($m.Split(':') | ForEach-Object { [Convert]::ToByte($_, 16) })
            $packet = New-Object byte[] 102
            for ($i = 0; $i -lt 6; $i++) { $packet[$i] = 255 }
            for ($i = 0; $i -lt 16; $i++) { [Array]::Copy($b, 0, $packet, 6 + $i * 6, 6) }
            foreach ($t in $targets) {
                foreach ($port in 9, 7) {
                    try {
                        $ep = New-Object System.Net.IPEndPoint ([System.Net.IPAddress]::Parse($t)), $port
                        [void]$udp.Send($packet, $packet.Length, $ep)
                        $sent++
                    } catch { }
                }
            }
        }
        Start-Sleep -Milliseconds 200
    }
} finally { $udp.Close() }
Write-Output "ORBIT-WOL sent $sent"
"""
WOL_SENT_RE = re.compile(r"ORBIT-WOL sent (\d+)")


def _ps_list(values: list[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def magic_script(macs: list[str], targets: list[str], bind: str | None) -> str:
    """The sender's PowerShell. Only checked MACs and IPv4 addresses go into it (nothing else is ever interpolated)."""
    good_macs = [m for m in (norm_mac(x) for x in macs) if m]
    good_targets = [t for t in targets if t == "255.255.255.255" or _ipv4(t)]
    if not good_macs or not good_targets:
        raise ValueError("no MAC or no address to send the wake-up to")
    b = _ipv4(bind) if bind else None
    return (
        MAGIC_SCRIPT.replace("__MACS__", _ps_list(good_macs))
        .replace("__TARGETS__", _ps_list(good_targets))
        .replace("__BIND__", f"'{b}'" if b else "$null")
    )


def packets_sent(output: str | None) -> int:
    m = WOL_SENT_RE.search(output or "")
    return int(m.group(1)) if m else 0


# ---- "Fix wake settings" -----------------------------------------------------------------------------------------

FIX_SCRIPT = r"""# Orbit: turn on wake-on-LAN for this PC's wired network card ("Fix wake settings"). Runs as SYSTEM.
# Changes only: the card's Wake on Magic Packet (+ its shutdown wake-on-LAN setting), "Allow this device to wake the
# computer", and when asked Fast Startup and "Hibernate after". The card restarts a few seconds after this script
# answers (a short network drop), so the answer always gets back to Orbit.
try { Remove-TypeData -TypeName System.Array -ErrorAction Stop } catch { }
$mac = '__MAC__'
$fastStartupOff = __FAST__
$hibernateAfterOff = __HIBER__
$changed = New-Object System.Collections.Generic.List[string]
$already = New-Object System.Collections.Generic.List[string]
$failed = New-Object System.Collections.Generic.List[string]
$before = [ordered]@{}   # the old value of everything that was changed (to put back by hand)
$restart = $false
$nic = $null
try {
    $nic = Get-NetAdapter -Physical -ErrorAction Stop |
        Where-Object { (([string]$_.MacAddress) -replace '-', ':').ToUpperInvariant() -eq $mac } |
        Select-Object -First 1
    if (-not $nic) { $failed.Add('no network card with MAC ' + $mac + ' on this PC') }
} catch { $failed.Add('find the network card: ' + $_.Exception.Message) }
if ($nic) {
    foreach ($kw in @('*WakeOnMagicPacket', 'S5WakeOnLan', 'EnablePME')) {
        $p = $null
        try {
            $p = Get-NetAdapterAdvancedProperty -Name $nic.Name -RegistryKeyword $kw -ErrorAction Stop
        } catch { continue }   # the driver has no such setting
        $label = [string]$p.DisplayName
        if (-not $label) { $label = $kw }
        if ([string](@($p.RegistryValue)[0]) -eq '1') { $already.Add($label); continue }
        try {
            Set-NetAdapterAdvancedProperty -Name $nic.Name -RegistryKeyword $kw -RegistryValue 1 -NoRestart `
                -ErrorAction Stop
            $changed.Add($label); $restart = $true
            $old = [string]$p.DisplayValue
            if (-not $old) { $old = [string](@($p.RegistryValue)[0]) }
            $before[$label] = $old
        } catch { $failed.Add($label + ': ' + $_.Exception.Message) }
    }
    $armedLabel = 'Allow this device to wake the computer'
    try {
        $pnp = [string]$nic.PnPDeviceID + '_'
        $w = Get-CimInstance -Namespace 'root\wmi' -ClassName 'MSPower_DeviceWakeEnable' -ErrorAction Stop |
            Where-Object { ([string]$_.InstanceName).StartsWith($pnp, [StringComparison]::OrdinalIgnoreCase) } |
            Select-Object -First 1
        if (-not $w) { throw 'the card is not in the wake list' }
        if ($w.Enable) { $already.Add($armedLabel) }
        else {
            Set-CimInstance -InputObject $w -Property @{ Enable = $true } -ErrorAction Stop
            $changed.Add($armedLabel)
            $before[$armedLabel] = 'off'
        }
    } catch {
        $msg = $_.Exception.Message
        & "$env:SystemRoot\System32\powercfg.exe" /deviceenablewake ([string]$nic.InterfaceDescription) | Out-Null
        if ($LASTEXITCODE -eq 0) { $changed.Add($armedLabel); $before[$armedLabel] = 'off' }
        else { $failed.Add($armedLabel + ': ' + $msg) }
    }
}
if ($fastStartupOff) {
    try {
        $key = 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power'
        $v = Get-ItemProperty -LiteralPath $key -Name 'HiberbootEnabled' -ErrorAction SilentlyContinue
        if ($v -and $v.HiberbootEnabled -eq 0) { $already.Add('Fast Startup off') }
        else {
            Set-ItemProperty -LiteralPath $key -Name 'HiberbootEnabled' -Value 0 -Type DWord -ErrorAction Stop
            $changed.Add('Fast Startup off')
            $was = 'Fast Startup setting was not set'
            if ($v) { $was = 'Fast Startup was on (HiberbootEnabled ' + $v.HiberbootEnabled + ')' }
            $before['Fast Startup off'] = $was
        }
    } catch { $failed.Add('Fast Startup: ' + $_.Exception.Message) }
}
if ($hibernateAfterOff) {
    $pc = "$env:SystemRoot\System32\powercfg.exe"
    $old = 'unknown'
    try {
        $q = & $pc /query SCHEME_CURRENT SUB_SLEEP HIBERNATEIDLE
        $secs = @($q | ForEach-Object {
            if ($_ -match 'Index:\s*0x([0-9a-fA-F]+)') { [Convert]::ToInt64($Matches[1], 16) }
        })
        if ($secs.Count -ge 2) {
            $old = 'on mains after ' + $secs[0] + ' s, on battery after ' + $secs[1] + ' s (0 = never)'
        }
    } catch { }
    & $pc /setacvalueindex SCHEME_CURRENT SUB_SLEEP HIBERNATEIDLE 0 | Out-Null
    $a = $LASTEXITCODE
    & $pc /setdcvalueindex SCHEME_CURRENT SUB_SLEEP HIBERNATEIDLE 0 | Out-Null
    & $pc /setactive SCHEME_CURRENT | Out-Null
    if ($a -eq 0) { $changed.Add('Hibernate after sleep: never'); $before['Hibernate after sleep: never'] = $old }
    else { $failed.Add('Hibernate after sleep: powercfg exit code ' + $a) }
}
if ($restart -and $nic) {
    # A new process outside this one (Win32_Process.Create), so the restart happens after this answer is sent.
    $cmd = 'powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command "Start-Sleep -Seconds 8; ' +
        'Get-NetAdapter -InterfaceIndex ' + [int]$nic.ifIndex + ' | Restart-NetAdapter -Confirm:$false"'
    try {
        $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd } `
            -ErrorAction Stop
        if ($r.ReturnValue -ne 0) { throw ('code ' + $r.ReturnValue) }
    } catch {
        $restart = $false
        $failed.Add('restart the network card (the change works after the PC restarts): ' + $_.Exception.Message)
    }
}
$result = [ordered]@{
    card = $(if ($nic) { [string]$nic.InterfaceDescription } else { $null })
    changed = [object[]]$changed.ToArray()
    already = [object[]]$already.ToArray()
    failed = [object[]]$failed.ToArray()
    before = $before
    restart = [bool]$restart
}
Write-Output ('ORBIT-WAKEFIX ' + (ConvertTo-Json -InputObject $result -Compress -Depth 3))
"""
FIX_RE = re.compile(r"ORBIT-WAKEFIX (\{.*\})")
RESTART_SECONDS = 8


def fix_script(mac: str, *, fast_startup_off: bool, hibernate_after_off: bool) -> str:
    m = norm_mac(mac)
    if m is None:
        raise ValueError("not a MAC address")
    return (
        FIX_SCRIPT.replace("__MAC__", m)
        .replace("__FAST__", "$true" if fast_startup_off else "$false")
        .replace("__HIBER__", "$true" if hibernate_after_off else "$false")
    )


@dataclass
class FixResult:
    found: bool  # the script's answer line was there
    card: str | None = None
    changed: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    restart: bool = False
    before: dict[str, str] = field(default_factory=dict)  # what was changed -> its old value (to put back by hand)


def parse_fix(output: str | None) -> FixResult:
    m = FIX_RE.search(output or "")
    if not m:
        return FixResult(found=False)
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return FixResult(found=False)
    if not isinstance(data, dict):
        return FixResult(found=False)

    def strings(key: str) -> list[str]:
        v = data.get(key)
        return [t for x in (v if isinstance(v, list) else []) if (t := _text(x, 200))]

    raw_before = data.get("before")
    before: dict[str, str] = {}
    if isinstance(raw_before, dict):
        for k, v in list(raw_before.items())[:12]:
            key, val = _text(k, 120), _text(v, 160)
            if key and val:
                before[key] = val
    return FixResult(
        found=True,
        card=_text(data.get("card"), 128),
        changed=strings("changed"),
        already=strings("already"),
        failed=strings("failed"),
        restart=data.get("restart") is True,
        before=before,
    )


def fix_summary(r: FixResult) -> str:
    parts: list[str] = []
    if r.changed:
        parts.append("Turned on / changed: " + ", ".join(r.changed) + ".")
    if r.already:
        parts.append("Already right: " + ", ".join(r.already) + ".")
    if r.failed:
        parts.append("Could not change: " + "; ".join(r.failed) + ".")
    if r.before:
        parts.append("Old values (to put back by hand): " + "; ".join(f"{k}: {v}" for k, v in r.before.items()) + ".")
    if r.restart:
        parts.append(f"The network card restarts about {RESTART_SECONDS} seconds after this (a short network drop).")
    parts.append("The device page shows the new settings after the PC's next report (within 15 minutes).")
    return " ".join(parts)
