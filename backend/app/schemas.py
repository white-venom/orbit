"""Pydantic request/response models matching docs/api-contract.md."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .timeutil import Ts

DeviceType = Literal["pc", "server", "rdp_server", "rdp_client", "firewall", "switch", "printer", "other", "unknown"]
DeviceState = Literal["pending", "approved", "retired"]
OnlineState = Literal["online", "offline", "unknown"]
InternetState = Literal["internet_ok", "lan_only", "offline", "unknown"]
Health = Literal["ok", "warning", "critical", "unknown"]
SessionState = Literal["active", "idle", "disconnected"]
LineKind = Literal["leased", "broadband"]
LineState = Literal["up", "degraded", "down", "unknown"]
FirewallBrand = Literal["fortigate", "sophos"]
Role = Literal["super_admin", "staff"]
Permission = Literal[
    "devices.view",
    "devices.manage",
    "rdp.view",
    "lines.view",
    "firewalls.view",
    "networks.view",
    "remote.connect",
    "remote.screenshot",
    "power.control",
    "firewall.control",
    "audit.view",
]
DeviceMetric = Literal["cpu", "ram", "rx", "tx", "latency"]
LineMetric = Literal["latency", "loss", "rx", "tx"]
Range = Literal["1h", "24h", "7d"]


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---- Auth / users -------------------------------------------------------------------


class ScopeModel(BaseModel):
    all: bool = False
    branch_ids: list[int] = Field(default_factory=list)
    room_ids: list[int] = Field(default_factory=list)


class UserOut(Out):
    id: int
    username: str
    full_name: str
    designation: str
    role: Role
    is_active: bool
    totp_enabled: bool
    # True after an admin set this user's password: every API except /auth/me, /auth/logout and
    # /auth/change-password answers 403 password_change_required until the user picks a new one.
    must_change_password: bool = False
    permissions: list[Permission]
    scope: ScopeModel
    last_login_at: Ts | None
    created_at: Ts


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    totp_code: str | None = Field(default=None, max_length=16)


class LoginOut(BaseModel):
    user: UserOut


class ChangePasswordIn(BaseModel):
    current_password: str = Field(max_length=256)
    new_password: str = Field(min_length=10, max_length=256)


class TotpSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


class TotpCodeIn(BaseModel):
    code: str = Field(max_length=16)


class PasswordIn(BaseModel):
    password: str = Field(max_length=256)


class UserCreateIn(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    full_name: str = Field(default="", max_length=120)
    designation: str = Field(default="", max_length=120)
    role: Role = "staff"
    password: str = Field(min_length=10, max_length=256)
    permissions: list[Permission] = Field(default_factory=list)
    scope: ScopeModel = Field(default_factory=ScopeModel)


class UserPatchIn(BaseModel):
    full_name: str | None = Field(default=None, max_length=120)
    designation: str | None = Field(default=None, max_length=120)
    role: Role | None = None
    permissions: list[Permission] | None = None
    scope: ScopeModel | None = None
    is_active: bool | None = None


class ResetPasswordIn(BaseModel):
    new_password: str = Field(min_length=10, max_length=256)
    # The acting admin proves who they are again before resetting someone else's password.
    admin_password: str = Field(max_length=256)


class PermissionOut(BaseModel):
    key: Permission
    label: str
    group: str
    phase: int


class UserList(BaseModel):
    items: list[UserOut]
    total: int


# ---- Events / overview -----------------------------------------------------------------


class EventOut(Out):
    id: int
    at: Ts
    severity: Literal["info", "warning", "critical"]
    kind: str
    title: str
    device_id: int | None
    line_id: int | None
    firewall_id: int | None


class SystemsCount(BaseModel):
    total: int
    online: int
    offline: int


class RdpCount(SystemsCount):
    sessions_active: int
    sessions_idle: int
    sessions_disconnected: int


class InternetCount(BaseModel):
    internet_ok: int
    lan_only: int
    offline: int
    unknown: int


class LinesCount(BaseModel):
    total: int
    up: int
    degraded: int
    down: int


class FirewallsCount(BaseModel):
    total: int
    ok: int
    warning: int
    critical: int
    unknown: int


class BranchCount(BaseModel):
    id: int
    name: str
    code: str
    online: int
    total: int


class OverviewOut(BaseModel):
    as_of: Ts
    systems: SystemsCount
    rdp_servers: RdpCount
    internet: InternetCount
    lines: LinesCount
    firewalls: FirewallsCount
    pending_devices: int
    unknown_devices: int
    branches: list[BranchCount]
    recent_events: list[EventOut]


# ---- Hierarchy -----------------------------------------------------------------------------


class RoomOut(BaseModel):
    id: int
    branch_id: int
    name: str
    code: str
    online: int
    total: int


class BranchOut(BaseModel):
    id: int
    name: str
    code: str
    is_head_office: bool
    rooms: list[RoomOut]
    online: int
    total: int


class BranchIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    code: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9]+$")
    is_head_office: bool = False


class BranchPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    code: str | None = Field(default=None, min_length=1, max_length=20, pattern=r"^[A-Za-z0-9]+$")
    is_head_office: bool | None = None


class RoomIn(BaseModel):
    branch_id: int
    name: str = Field(min_length=1, max_length=120)
    code: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9]+$")


class RoomPatch(BaseModel):
    branch_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    code: str | None = Field(default=None, min_length=1, max_length=20, pattern=r"^[A-Za-z0-9]+$")


# ---- RDP --------------------------------------------------------------------------------------


class ProcessOut(BaseModel):
    name: str
    title: str | None = None
    cpu_pct: float | None = None
    mem_mb: float | None = None


class RdpSessionOut(BaseModel):
    id: int
    server_id: int
    server_name: str
    session_id: int
    username: str
    state: SessionState
    client_name: str | None
    client_ip: str | None
    client_device_id: int | None
    client_branch_name: str | None
    client_room_name: str | None
    logon_at: Ts
    idle_seconds: int | None
    ended_at: Ts | None
    processes: list[ProcessOut]


class RdpSessionList(BaseModel):
    items: list[RdpSessionOut]
    total: int
    as_of: Ts


class RdpHistoryList(BaseModel):
    items: list[RdpSessionOut]
    total: int


# ---- Devices ------------------------------------------------------------------------------------


class DeviceSummary(BaseModel):
    id: int
    hostname: str
    serial: str
    type: DeviceType
    state: DeviceState
    online: OnlineState
    internet: InternetState
    health: Health
    branch_id: int | None
    room_id: int | None
    branch_name: str | None
    room_name: str | None
    primary_ip: str | None
    os_name: str | None
    logged_in_user: str | None
    uptime_seconds: int | None
    last_seen_at: Ts | None
    last_input_at: Ts | None
    rx_bps: float | None
    tx_bps: float | None
    sessions_count: int | None
    # Scan-found devices only: printer | windows | camera | network_device | linux | web_device | unknown
    guessed_kind: str | None = None


class DiskOut(BaseModel):
    name: str
    size_gb: float
    free_gb: float
    media: str


class HardwareOut(BaseModel):
    manufacturer: str = ""
    model: str = ""
    cpu: str = ""
    cpu_cores: int = 0
    ram_gb: float = 0
    disks: list[DiskOut] = Field(default_factory=list)
    bios_serial: str = ""


class OsOut(BaseModel):
    name: str = ""
    version: str = ""
    build: str = ""
    install_date: str | None = None
    last_boot_at: str | None = None


class IpOut(BaseModel):
    interface: str
    ip: str
    prefix: int
    mac: str
    gateway: str | None = None
    dhcp: bool = False


class PortOut(BaseModel):
    proto: Literal["tcp", "udp"]
    port: int
    address: str
    process: str


class SoftwareOut(BaseModel):
    name: str
    version: str = ""
    publisher: str = ""
    installed_on: str | None = None


class AntivirusOut(BaseModel):
    name: str
    enabled: bool
    up_to_date: bool


class WindowsUpdateOut(BaseModel):
    pending_count: int | None = None  # null until the agent's first Windows Update scan
    last_installed_at: str | None = None


class SecurityOut(BaseModel):
    antivirus: AntivirusOut | None = None
    windows_update: WindowsUpdateOut | None = None


RiskSeverity = Literal["critical", "warning", "info"]
SecurityIssueKind = Literal["antivirus_off", "antivirus_outdated", "updates_pending", "risky_port", "disk_low"]


class RiskyPortOut(BaseModel):
    proto: Literal["tcp", "udp"]
    port: int
    address: str
    process: str
    name: str
    severity: RiskSeverity
    reason: str
    fix: str


class SecurityIssueOut(BaseModel):
    kind: SecurityIssueKind
    severity: RiskSeverity
    title: str
    detail: str
    port: int | None = None


# Fleet view: GET /security
class SecurityTotals(BaseModel):
    devices: int
    with_issues: int
    critical: int
    warning: int


class AntivirusCount(BaseModel):
    ok: int
    off: int
    outdated: int
    unknown: int


class UpdatesCount(BaseModel):
    up_to_date: int
    pending: int
    unknown: int


class RiskyPortGroupOut(BaseModel):
    port: int
    proto: Literal["tcp", "udp"]
    name: str
    severity: RiskSeverity
    device_count: int


class FleetIssueOut(SecurityIssueOut):
    device_id: int
    hostname: str
    branch_name: str | None
    room_name: str | None


class SecurityFleetOut(BaseModel):
    as_of: Ts
    totals: SecurityTotals
    antivirus: AntivirusCount
    updates: UpdatesCount
    risky_ports: list[RiskyPortGroupOut]
    issues: list[FleetIssueOut]


class RemoteOut(BaseModel):
    mesh_node_id: str | None
    rdp_address: str | None


LogonEventKind = Literal["logon", "logoff", "failed", "lock", "unlock"]


class LogonEventOut(BaseModel):
    id: int
    at: Ts
    event: LogonEventKind
    username: str
    domain: str | None
    logon_type: int | None
    logon_type_label: str | None
    source_ip: str | None
    source_host: str | None
    device_id: int
    hostname: str
    branch_name: str | None
    room_name: str | None


class LogonList(BaseModel):
    items: list[LogonEventOut]
    total: int


class DeviceDetail(DeviceSummary):
    hardware: HardwareOut
    os: OsOut
    ips: list[IpOut]
    open_ports: list[PortOut]
    software: list[SoftwareOut]
    security: SecurityOut
    risky_ports: list[RiskyPortOut] = Field(default_factory=list)
    security_issues: list[SecurityIssueOut] = Field(default_factory=list)
    sessions: list[RdpSessionOut]
    last_logons: list[LogonEventOut] = Field(default_factory=list)
    remote: RemoteOut
    zabbix_host_id: str | None
    agent_version: str | None
    notes: str | None


class DeviceList(BaseModel):
    items: list[DeviceSummary]
    total: int
    as_of: Ts


class PendingList(BaseModel):
    items: list[DeviceSummary]
    total: int


class MetricsOut(BaseModel):
    metric: str
    unit: str
    points: list[tuple[Ts, float]]


class ApproveIn(BaseModel):
    room_id: int
    type: DeviceType | None = None


class ApproveBulkIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=1000)
    room_id: int | None = None
    use_naming_rule: bool = False


class SkippedOut(BaseModel):
    id: int
    reason: str


class ApproveBulkOut(BaseModel):
    approved: int
    skipped: list[SkippedOut]


class DeviceCreateIn(BaseModel):
    hostname: str = Field(min_length=1, max_length=128)
    type: DeviceType
    ip: str = Field(min_length=1, max_length=64)
    room_id: int
    serial: str | None = Field(default=None, max_length=128)
    notes: str | None = None


class DevicePatchIn(BaseModel):
    hostname: str | None = Field(default=None, min_length=1, max_length=128)
    type: DeviceType | None = None
    room_id: int | None = None
    notes: str | None = None


# ---- Locations: bulk moves, naming rule, CSV layout ----------------------------------------------


class BulkUpdateIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=2000)
    room_id: int | None = None
    type: DeviceType | None = None


class BulkUpdateOut(BaseModel):
    updated: int
    skipped: list[SkippedOut]


class PlaceByNameIn(BaseModel):
    dry_run: bool = True
    ids: list[int] | None = Field(default=None, max_length=5000)


class PlaceMove(BaseModel):
    id: int
    hostname: str
    from_room_id: int | None
    from_label: str | None
    to_room_id: int
    to_label: str


class PlaceUnmatched(BaseModel):
    id: int
    hostname: str
    reason: str


class PlaceByNameOut(BaseModel):
    moves: list[PlaceMove]
    unmatched: list[PlaceUnmatched]
    already_placed: int
    applied: bool


class ImportLayoutIn(BaseModel):
    csv: str = Field(max_length=1_000_000)
    dry_run: bool = True


class TypeChange(BaseModel):
    from_type: DeviceType = Field(serialization_alias="from")
    to_type: DeviceType = Field(serialization_alias="to")


class ImportRowOut(BaseModel):
    line: int
    hostname: str
    device_id: int | None
    action: Literal["move", "update", "no_change", "error"]
    from_label: str | None = Field(default=None, serialization_alias="from")
    to_label: str | None = Field(default=None, serialization_alias="to")
    type_change: TypeChange | None = None
    notes_change: bool = False
    error: str | None = None


class ImportLayoutOut(BaseModel):
    rows: list[ImportRowOut]
    applied: bool


class RdpServerOut(DeviceSummary):
    sessions_active: int
    sessions_idle: int
    sessions_disconnected: int
    cpu_pct: float | None
    ram_pct: float | None


class RdpServerList(BaseModel):
    items: list[RdpServerOut]
    as_of: Ts


# ---- Lines ----------------------------------------------------------------------------------------


class StaticIpCheckOut(BaseModel):
    ip: str
    outside_ok: bool | None
    latency_ms: float | None


class LineOut(BaseModel):
    id: int
    name: str
    kind: LineKind
    isp: str
    circuit_id: str | None
    speed_mbps: int | None
    branch_id: int | None
    branch_name: str | None
    gateway_ip: str | None
    static_ips: list[str]
    firewall_id: int | None
    firewall_port: str | None
    support_phone: str | None
    state: LineState
    latency_ms: float | None
    loss_pct: float | None
    rx_bps: float | None
    tx_bps: float | None
    inside_ok: bool | None
    outside_ok: bool | None
    static_ip_checks: list[StaticIpCheckOut]
    uptime_pct_30d: float | None
    last_change_at: Ts | None


class LineList(BaseModel):
    items: list[LineOut]
    as_of: Ts


class LineIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: LineKind
    isp: str = Field(default="", max_length=120)
    circuit_id: str | None = Field(default=None, max_length=120)
    speed_mbps: int | None = Field(default=None, ge=0)
    branch_id: int | None = None
    gateway_ip: str | None = Field(default=None, max_length=64)
    static_ips: list[str] = Field(default_factory=list)
    firewall_id: int | None = None
    firewall_port: str | None = Field(default=None, max_length=40)
    support_phone: str | None = Field(default=None, max_length=40)


class LinePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    kind: LineKind | None = None
    isp: str | None = Field(default=None, max_length=120)
    circuit_id: str | None = Field(default=None, max_length=120)
    speed_mbps: int | None = Field(default=None, ge=0)
    branch_id: int | None = None
    gateway_ip: str | None = Field(default=None, max_length=64)
    static_ips: list[str] | None = None
    firewall_id: int | None = None
    firewall_port: str | None = Field(default=None, max_length=40)
    support_phone: str | None = Field(default=None, max_length=40)


# ---- Firewalls ----------------------------------------------------------------------------------


class WanOut(BaseModel):
    name: str
    line_id: int | None
    state: LineState
    rx_bps: float | None
    tx_bps: float | None


class VpnTunnelOut(BaseModel):
    name: str
    up: bool


class FirewallOut(BaseModel):
    id: int
    name: str
    brand: FirewallBrand
    model: str | None
    mgmt_ip: str
    branch_id: int | None
    branch_name: str | None
    firmware: str | None
    health: Health
    online: OnlineState
    cpu_pct: float | None
    mem_pct: float | None
    sessions: int | None
    uptime_seconds: int | None
    wan: list[WanOut]
    vpn_tunnels: list[VpnTunnelOut]
    threats_24h: int | None
    api_connected: bool
    snmp_connected: bool


class FirewallList(BaseModel):
    items: list[FirewallOut]
    as_of: Ts


class FirewallIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    brand: FirewallBrand
    model: str | None = Field(default=None, max_length=80)
    mgmt_ip: str = Field(min_length=1, max_length=64)
    branch_id: int | None = None
    snmp: dict[str, Any] = Field(default_factory=dict)
    api_token: str | None = None


class FirewallPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    model: str | None = Field(default=None, max_length=80)
    mgmt_ip: str | None = Field(default=None, min_length=1, max_length=64)
    branch_id: int | None = None
    snmp: dict[str, Any] | None = None
    api_token: str | None = None


class FirewallTestOut(BaseModel):
    snmp_ok: bool
    api_ok: bool
    message: str


# ---- Networks ----------------------------------------------------------------------------------


class NetworkOut(BaseModel):
    id: int
    cidr: str
    name: str | None
    source: Literal["firewall", "manual", "agent"]
    firewall_id: int | None
    branch_id: int | None
    room_id: int | None
    gateway: str | None
    vlan: int | None
    devices_total: int
    devices_online: int


class NetworkList(BaseModel):
    items: list[NetworkOut]


class NetworkIn(BaseModel):
    cidr: str = Field(max_length=64)
    name: str | None = Field(default=None, max_length=120)
    source: Literal["firewall", "manual", "agent"] = "manual"
    firewall_id: int | None = None
    branch_id: int | None = None
    room_id: int | None = None
    gateway: str | None = Field(default=None, max_length=64)
    vlan: int | None = Field(default=None, ge=1, le=4094)


class NetworkPatch(BaseModel):
    cidr: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=120)
    firewall_id: int | None = None
    branch_id: int | None = None
    room_id: int | None = None
    gateway: str | None = Field(default=None, max_length=64)
    vlan: int | None = Field(default=None, ge=1, le=4094)


# ---- Audit / health ---------------------------------------------------------------------------


class AuditOut(Out):
    id: int
    at: Ts
    user_id: int | None
    username: str
    action: str
    target_type: str | None
    target_id: int | None
    detail: dict[str, Any]
    ip: str


class AuditList(BaseModel):
    items: list[AuditOut]
    total: int


class HealthOut(BaseModel):
    status: str
    version: str
    data_source: Literal["demo", "zabbix"]
    db: str
