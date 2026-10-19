"""Live data provider interface. Orbit's DB holds inventory; a provider supplies live state."""

from __future__ import annotations

import socket
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..exchange_lines import ProbeResult
from ..models import Device, Firewall, Line

if TYPE_CHECKING:
    from ..firewalls.credentials import ApiCredentials

METRIC_UNITS: dict[str, str] = {
    "cpu": "%",
    "ram": "%",
    "rx": "bps",
    "tx": "bps",
    "latency": "ms",
    "loss": "%",
}
RANGE_SECONDS: dict[str, int] = {"1h": 3600, "24h": 86400, "7d": 7 * 86400}
RANGE_STEP: dict[str, int] = {"1h": 60, "24h": 600, "7d": 3600}


@dataclass
class DeviceLive:
    online: str = "unknown"  # online_state
    internet: str = "unknown"  # internet_state
    health: str = "unknown"
    uptime_seconds: int | None = None
    rx_bps: float | None = None
    tx_bps: float | None = None
    cpu_pct: float | None = None
    ram_pct: float | None = None
    logged_in_user: str | None = None
    last_input_at: datetime | None = None
    last_seen_at: datetime | None = None
    users_count: int | None = None  # logged-in user sessions now (orbit.users); None = unknown
    # Health without the "LAN only" (scope=internet) triggers. Used when internet isn't expected on the
    # device (all its IPs in trading networks); None = same as health.
    health_lan_ok: str | None = None
    # The most screens any signed-in session reports (orbit.users screens, session helper); None = not reported.
    screens_max: int | None = None
    # Online only through MeshCentral: Zabbix is silent while the remote-control agent is connected (request 117,
    # app/orbit_health.py mesh_presence). Shown as "Online, monitoring agent missing", never as Offline.
    monitoring_missing: bool = False


@dataclass
class LiveScreen:
    """One screen of a user's session (session helper: [System.Windows.Forms.Screen]::AllScreens)."""

    w: int
    h: int
    primary: bool = False


@dataclass
class LiveProcess:
    name: str
    title: str | None = None
    cpu_pct: float | None = None
    mem_mb: float | None = None


@dataclass
class LiveSession:
    session_id: int
    username: str
    state: str  # session_state
    logon_at: datetime
    client_name: str | None = None
    client_ip: str | None = None
    idle_seconds: int | None = None
    processes: list[LiveProcess] = field(default_factory=list)
    # PC Helper times (orbit.users): when the user connected, when the session was disconnected, the last keyboard or
    # mouse input. None when the agent doesn't send them.
    connect_at: datetime | None = None
    disconnect_at: datetime | None = None
    last_input_at: datetime | None = None


@dataclass
class LiveApp:
    """One program name in a user's session, summed over its processes."""

    name: str
    count: int = 1
    cpu_pct: float | None = None
    mem_mb: float | None = None


@dataclass
class LiveUser:
    """One logged-in user session with its resource use (orbit.users, see docs/zabbix-items.md).
    cpu_pct is a share of the whole machine; connections counts established TCP connections
    (a network-activity proxy: Windows has no per-user byte counter)."""

    session_id: int
    username: str
    state: str  # session_state
    logon_at: datetime | None = None
    connect_at: datetime | None = None
    disconnect_at: datetime | None = None
    last_input_at: datetime | None = None
    domain: str | None = None
    client_name: str | None = None
    client_ip: str | None = None
    idle_seconds: int | None = None
    cpu_pct: float | None = None
    mem_mb: float | None = None
    process_count: int | None = None
    disk_read_bps: float | None = None
    disk_write_bps: float | None = None
    gpu_pct: float | None = None
    connections: int | None = None
    top_apps: list[LiveApp] = field(default_factory=list)
    processes: list[LiveProcess] = field(default_factory=list)  # running apps with window titles (RDP view)
    # Agent 0.3.0: the agent version of the session helper running in this session (None: older helper, none, or an
    # older agent that doesn't send the field). helper_reported: the agent sends the field at all (0.3.0+).
    helper_version: str | None = None
    helper_reported: bool = False
    # The WTS station: "Console" for the machine's own screen, "RDP-Tcp#N" for a Remote Desktop session, None when not
    # sent (older data) or none (a disconnected session).
    station: str | None = None
    # The session's screens (agent 0.3.0+ helper); None = not reported (older helper or agent), [] never used.
    screens: list[LiveScreen] | None = None


@dataclass
class LiveUsers:
    """Everything orbit.users says about one machine. An empty `users` list = no one logged in."""

    cpu_count: int | None = None
    mem_total_mb: float | None = None
    gpu_available: bool | None = None
    collected_at: datetime | None = None
    users: list[LiveUser] = field(default_factory=list)
    cpu_window_s: float | None = None  # seconds the CPU / disk / GPU values cover (None: not sent)


def users_to_sessions(lu: LiveUsers) -> list[LiveSession]:
    """RDP session view of the same data (sessions without a logon time are left out)."""
    out: list[LiveSession] = []
    for u in lu.users:
        if u.logon_at is None:
            continue
        procs = u.processes or [LiveProcess(name=a.name, cpu_pct=a.cpu_pct, mem_mb=a.mem_mb) for a in u.top_apps]
        out.append(
            LiveSession(
                session_id=u.session_id,
                username=u.username,
                state=u.state,
                logon_at=u.logon_at,
                client_name=u.client_name,
                client_ip=u.client_ip,
                idle_seconds=u.idle_seconds,
                processes=procs,
                connect_at=u.connect_at,
                disconnect_at=u.disconnect_at,
                last_input_at=u.last_input_at,
            )
        )
    return out


@dataclass
class LiveLogon:
    """One Windows logon event from orbit.logons (see docs/zabbix-items.md)."""

    at: datetime
    event: str  # logon | logoff | failed | lock | unlock
    username: str
    domain: str | None = None
    logon_type: int | None = None
    source_ip: str | None = None
    source_host: str | None = None
    logon_id: str = ""
    session_id: int | None = None  # lock / unlock: the Windows session (agents from this release on)


@dataclass
class StaticIpCheck:
    ip: str
    outside_ok: bool | None = None
    latency_ms: float | None = None


@dataclass
class LineLive:
    state: str = "unknown"  # line_state
    latency_ms: float | None = None
    loss_pct: float | None = None
    rx_bps: float | None = None
    tx_bps: float | None = None
    inside_ok: bool | None = None
    outside_ok: bool | None = None
    static_ip_checks: list[StaticIpCheck] = field(default_factory=list)
    uptime_pct_30d: float | None = None
    # Exchange lines: one result per probe IP, and uptime counted only inside market hours.
    probe_checks: list[ProbeResult] = field(default_factory=list)
    market_uptime_today_pct: float | None = None
    market_uptime_30d_pct: float | None = None


@dataclass
class WanLive:
    name: str
    line_id: int | None
    state: str
    rx_bps: float | None = None
    tx_bps: float | None = None


@dataclass
class FirewallLive:
    health: str = "unknown"
    online: str = "unknown"
    cpu_pct: float | None = None
    mem_pct: float | None = None
    sessions: int | None = None
    uptime_seconds: int | None = None
    firmware: str | None = None
    wan: list[WanLive] = field(default_factory=list)
    vpn_tunnels: list[dict[str, Any]] = field(default_factory=list)
    threats_24h: int | None = None
    api_connected: bool = False
    snmp_connected: bool = False
    # Why SNMP / the API isn't working, one plain line each (None when it works, isn't set up, or the API
    # hasn't been tested since the backend started).
    snmp_error: str | None = None
    api_error: str | None = None


@dataclass
class FirewallTest:
    snmp_ok: bool
    api_ok: bool
    message: str
    # Read from the firewall's API during the test (None when the API wasn't reached).
    firmware: str | None = None
    model: str | None = None
    # The SNMP and API parts of `message` on their own (None in demo mode).
    snmp_message: str | None = None
    api_message: str | None = None
    # Orbit's own monitoring host of the firewall when the test created or found it (saved on the firewall).
    linked_host_id: str | None = None


@dataclass
class SwitchPortLive:
    """One physical port of a managed switch (IF-MIB + BRIDGE-MIB + LLDP-MIB, see app/switches.py)."""

    index: int  # ifIndex
    name: str
    alias: str = ""
    admin_up: bool = True
    oper_up: bool = False
    speed_mbps: int | None = None
    rx_bps: float | None = None  # traffic into the switch on this port
    tx_bps: float | None = None
    errors_in: float | None = None  # errors per second (Zabbix "change per second")
    errors_out: float | None = None
    macs: list[str] = field(default_factory=list)  # learned MACs (forwarding table)
    neighbor: str | None = None  # LLDP neighbour system name
    neighbor_is_switch: bool = False  # LLDP neighbour advertises the bridge capability


@dataclass
class SwitchLive:
    model: str | None = None
    uptime_seconds: int | None = None
    ports: list[SwitchPortLive] = field(default_factory=list)
    firmware: str | None = None  # parsed from sysDescr when it names a version


Points = list[tuple[datetime, float]]


class Provider(ABC):
    name: str = "base"

    @abstractmethod
    def device_live(self, devices: list[Device]) -> dict[int, DeviceLive]:
        """Live state for each device id. Missing ids mean 'unknown'."""

    @abstractmethod
    def sessions(self, servers: list[Device]) -> dict[int, list[LiveSession]]:
        """Current RDP sessions per RDP server id. Servers without data are left out."""

    def logon_events(self, devices: list[Device]) -> dict[int, list[LiveLogon]]:
        """New logon events per device id since the provider's last call (duplicates are fine,
        the caller de-duplicates). The demo provider has none: its history is seeded."""
        return {}

    def users(self, devices: list[Device]) -> dict[int, LiveUsers]:
        """Logged-in users and their resource use per device id (orbit.users). Devices without
        fresh data are left out (unknown), which is different from an empty user list."""
        return {}

    @abstractmethod
    def line_live(self, lines: list[Line]) -> dict[int, LineLive]: ...

    @abstractmethod
    def firewall_live(self, firewalls: list[Firewall], lines: list[Line]) -> dict[int, FirewallLive]: ...

    @abstractmethod
    def device_metrics(self, device: Device, metric: str, range_: str) -> Points: ...

    @abstractmethod
    def line_metrics(self, line: Line, metric: str, range_: str) -> Points: ...

    @abstractmethod
    def test_firewall(
        self, firewall: Firewall, snmp: dict[str, Any] | None, api: ApiCredentials | None
    ) -> FirewallTest: ...

    def firewall_panel(self, firewall: Firewall, api: ApiCredentials) -> dict[str, Any]:
        """Request 53: the firewall's IPs, port-forwards and rules through its read-only API login. Raises
        firewalls.ApiError with a plain message."""
        from ..firewalls import read_panel

        return read_panel(firewall.brand, firewall.mgmt_ip, api)

    def switch_live(self, switches: list[Device], known: list[Device]) -> dict[int, SwitchLive]:
        """Port table per managed switch id. `known` is every live device (the demo builds its
        forwarding tables from their MACs; real providers ignore it). Switches without data are left out."""
        return {}

    def link_switch(self, hostname: str, ip: str, snmp: dict[str, Any] | None) -> str | None:
        """Create or find the monitoring host for a manually added switch. Returns the host id,
        or None when the provider has no such host (demo). Raises on a provider error."""
        return None

    def link_line(self, line: Line) -> str | None:
        """Create or update the monitoring host of an exchange line (ping checks of its probe IPs).
        Returns the host id, or None when the provider has no such host (demo). Raises on a provider error."""
        return None

    def unlink_line(self, line: Line) -> None:
        """Remove the monitoring host that link_line created for a deleted line (best effort)."""
        return None

    def link_firewall(self, firewall: Firewall, snmp: dict[str, Any]) -> str | None:
        """Create or update the firewall's SNMP monitoring host from its saved SNMP settings. Returns the id of
        the host Orbit manages, or None when a host made by hand already covers the firewall (left as it is) or
        the provider has no such host (demo). Raises on a provider error."""
        return None

    def unlink_firewall(self, firewall: Firewall) -> bool:
        """Remove the monitoring host that link_firewall created (only Orbit's own). True when one was removed.
        Raises on a provider error."""
        return False

    def set_line_checker(self, device: Device, ips: list[str]) -> None:
        """Tell a line-checker device which trading-line IPs to ping (all lines assigned to it; [] = none).
        No-op when the provider has no such setting (demo). Raises on a provider error."""
        return None


def tcp_reachable(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
