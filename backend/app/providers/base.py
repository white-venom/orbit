"""Live data provider interface. Orbit's DB holds inventory; a provider supplies live state."""

from __future__ import annotations

import socket
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..models import Device, Firewall, Line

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


@dataclass
class FirewallTest:
    snmp_ok: bool
    api_ok: bool
    message: str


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

    @abstractmethod
    def line_live(self, lines: list[Line]) -> dict[int, LineLive]: ...

    @abstractmethod
    def firewall_live(self, firewalls: list[Firewall], lines: list[Line]) -> dict[int, FirewallLive]: ...

    @abstractmethod
    def device_metrics(self, device: Device, metric: str, range_: str) -> Points: ...

    @abstractmethod
    def line_metrics(self, line: Line, metric: str, range_: str) -> Points: ...

    @abstractmethod
    def test_firewall(self, firewall: Firewall, snmp: dict[str, Any] | None, api_token: str | None) -> FirewallTest: ...


def tcp_reachable(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
