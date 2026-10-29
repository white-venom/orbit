"""Pydantic request/response models matching docs/api-contract.md."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from .risk import ActivationStatus, AntivirusState
from .timeutil import Ts
from .wake import WakeReadinessOut

DeviceType = Literal[
    "pc", "server", "rdp_server", "shared_pc", "rdp_client", "firewall", "switch", "printer", "other", "unknown"
]
NetworkPurpose = Literal["trading", "internet", "office", "branch", "management", "unknown"]
RoomKind = Literal["office", "trading", "server", "other"]  # PC placement (app/placement.py)
DeviceState = Literal["pending", "approved", "retired"]
DiscoveredBy = Literal["agent", "scan", "manual", "rdp"]
OnlineState = Literal["online", "offline", "unknown"]
InternetState = Literal["internet_ok", "lan_only", "offline", "unknown"]
Health = Literal["ok", "warning", "critical", "unknown"]
SessionState = Literal["active", "idle", "disconnected"]
LineKind = Literal["exchange", "internet", "broadband"]
LineState = Literal["up", "degraded", "down", "unknown"]
Segment = Literal["NSE", "BSE", "MCX", "NCDEX"]
CheckMethod = Literal["agent", "server"]
PairRole = Literal["primary", "backup"]
PairState = Literal["ok", "degraded", "backup", "lost", "unknown"]


def _line_kind_alias(value: Any) -> Any:
    """ "leased" (before migration 0008) means an internet leased line."""
    return "internet" if value == "leased" else value


LineKindIn = Annotated[LineKind, BeforeValidator(_line_kind_alias)]
FirewallBrand = Literal["fortigate", "sophos"]
Role = Literal["super_admin", "staff"]
Permission = Literal[
    "devices.view",
    "devices.manage",
    "rdp.view",
    "lines.view",
    "firewalls.view",
    "networks.view",
    "remote.view",
    "remote.control",
    "remote.screenshot",
    "power.control",
    "scripts.run",
    "software.install",
    "devices.install",
    "power.schedule",
    "messages.send",
    "updates.install",
    "reports.work_hours",
    "reports.app_usage",
    "reports.compliance",
    "reports.clipboard",
    "restrictions.view",
    "restrictions.assign",
    "restrictions.unlock",
    "firewall.control",
    "audit.view",
    "alerts.view",
    "alerts.manage",
    "placement.view",
    "placement.manage",
]


def _permission_alias(value: Any) -> Any:
    """ "remote.connect" (before migration 0013) means "remote.control". Accepted on input for one release."""
    return "remote.control" if value == "remote.connect" else value


PermissionIn = Annotated[Permission, BeforeValidator(_permission_alias)]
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
    # "Remember me on this computer" (sent with both the password and the 2FA step). Ignored when a super admin
    # turned the option off.
    remember: bool = False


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


class TotpDisableIn(BaseModel):
    """Turning 2-step verification off needs both the password and a current code (security review C16)."""

    password: str = Field(max_length=256)
    code: str = Field(default="", max_length=16)


class StepUpIn(BaseModel):
    """Confirm it's you before a sensitive action: your password, or a 2FA code (required when 2FA is on)."""

    password: str | None = Field(default=None, max_length=256)
    totp_code: str | None = Field(default=None, max_length=16)


class StepUpOut(BaseModel):
    expires_at: Ts


class StepUpStateOut(BaseModel):
    active: bool
    expires_at: Ts | None = None
    # ["password"], or ["totp"] for someone who has 2-step verification on (then the code is required).
    methods: list[Literal["password", "totp"]]
    # How long a new confirmation lasts (Settings > Sign-in), for "You won't be asked again for N minutes".
    minutes: int = 30


class UserCreateIn(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    full_name: str = Field(default="", max_length=120)
    designation: str = Field(default="", max_length=120)
    role: Role = "staff"
    password: str = Field(min_length=10, max_length=256)
    permissions: list[PermissionIn] = Field(default_factory=list)
    scope: ScopeModel = Field(default_factory=ScopeModel)


class UserPatchIn(BaseModel):
    full_name: str | None = Field(default=None, max_length=120)
    designation: str | None = Field(default=None, max_length=120)
    role: Role | None = None
    permissions: list[PermissionIn] | None = None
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
    # What happened since, shown next to an old event without changing it, e.g. "approved" on a
    # "New device waiting for approval" event whose device was approved later.
    outcome: str | None = None


class SystemsCount(BaseModel):
    total: int
    online: int
    offline: int


class RdpCount(SystemsCount):
    """RDP hosts: rack RDP servers, shared PCs, and PCs / servers that host sessions from other machines now."""

    sessions_active: int
    sessions_idle: int
    sessions_disconnected: int
    # The hosts by device type, e.g. {"rdp_server": 12, "shared_pc": 1, "pc": 1}; sums to `total`.
    hosts_by_type: dict[str, int] = Field(default_factory=dict)


class InternetCount(BaseModel):
    internet_ok: int
    lan_only: int  # LAN only where internet is expected (a warning)
    offline: int
    unknown: int
    # LAN only on devices whose IPs are all in trading networks: normal, not counted in lan_only.
    lan_only_expected: int = 0


class LinesCountPart(BaseModel):
    total: int = 0
    up: int = 0
    degraded: int = 0
    down: int = 0


class LinesCount(LinesCountPart):
    """All lines, plus the same counts for exchange lines and for internet lines (leased + broadband)."""

    exchange: LinesCountPart = Field(default_factory=LinesCountPart)
    internet: LinesCountPart = Field(default_factory=LinesCountPart)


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
    rdp_pending_devices: int = 0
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
    offline: int = 0  # really offline; the rest of total - online is "unknown" (e.g. agentless PCs)
    kind: RoomKind = "office"  # PC placement: what the room is for
    ip_ranges: int = 0  # how many IP ranges belong to the room (Locations -> IP ranges)


class BranchOut(BaseModel):
    id: int
    name: str
    code: str
    is_head_office: bool
    rooms: list[RoomOut]
    online: int
    total: int
    offline: int = 0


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
    kind: RoomKind = "office"


class RoomPatch(BaseModel):
    branch_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    code: str | None = Field(default=None, min_length=1, max_length=20, pattern=r"^[A-Za-z0-9]+$")
    kind: RoomKind | None = None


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
    # The address the server's logons came from when that is safe to tell (rdp_clients.client_ips), else the one the
    # client reported; client_ip_reported = the client's own report, only when it differs.
    client_ip: str | None
    client_ip_reported: str | None = None
    client_device_id: int | None
    client_user_name: str | None = None  # the person at the client PC (request 103)
    client_branch_name: str | None
    client_room_name: str | None
    logon_at: Ts
    # PC Helper times (null when the agent doesn't send them): connected since, disconnected at, last keyboard / mouse.
    connect_at: Ts | None = None
    disconnect_at: Ts | None = None
    last_input_at: Ts | None = None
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


# ---- Logged-in users and their resources (orbit.users) -----------------------------------------


class UserAppOut(BaseModel):
    name: str
    count: int = 1
    cpu_pct: float | None = None
    mem_mb: float | None = None


class ScreenOut(BaseModel):
    """One screen of a signed-in session (session helper, agent 0.3.0+): resolution in pixels."""

    w: int
    h: int
    primary: bool = False


class DeviceUserOut(BaseModel):
    """One logged-in user session on a device. cpu_pct / mem_pct are shares of the whole machine.
    connections = established TCP connections of the user's programs: a network-activity proxy,
    not bytes (Windows has no reliable per-user network counter)."""

    session_id: int
    username: str
    domain: str | None = None
    state: SessionState
    logon_at: Ts | None = None
    connect_at: Ts | None = None
    disconnect_at: Ts | None = None
    last_input_at: Ts | None = None
    idle_seconds: int | None = None
    # The screen is locked since then (the newest lock of this user with no unlock after it, since the logon; Windows
    # 4800 / 4801 through orbit.logons and Orbit Live). null = not locked, or not known.
    locked_at: Ts | None = None
    client_name: str | None = None
    client_ip: str | None = None
    client_device_id: int | None = None
    client_branch_name: str | None = None
    client_room_name: str | None = None
    cpu_pct: float | None = None
    mem_mb: float | None = None
    mem_pct: float | None = None
    process_count: int | None = None
    disk_read_bps: float | None = None
    disk_write_bps: float | None = None
    gpu_pct: float | None = None
    connections: int | None = None
    top_apps: list[UserAppOut] = Field(default_factory=list)
    # Agent 0.3.0: the session helper's agent version in this session (null: older helper, none, or older agent), and
    # a short note when it is older than the device's agent or missing (app/device_users.py helper_note).
    helper_version: str | None = None
    helper_note: str | None = None
    # This session's screens (a Remote Desktop session with several monitors lists them too); null = not reported.
    screens: list[ScreenOut] | None = None
    # The WTS station: "Console" (the machine's own screen), "RDP-Tcp#N" (Remote Desktop); null = not reported / none.
    station: str | None = None


class UsersTotalsOut(BaseModel):
    """Machine totals from the same sample, so shares can be shown. null in DeviceDetail = no fresh data."""

    cpu_count: int | None = None
    mem_total_mb: float | None = None
    gpu_available: bool | None = None
    collected_at: Ts | None = None
    # Seconds the CPU / disk / GPU values are averaged over (about 60 = since the previous run; a few seconds =
    # a short sample taken in the same run). null = not sent (agents older than 0.2.1).
    cpu_window_s: float | None = None


class UserLoadOut(BaseModel):
    """Per-user slice of an RDP server's CPU and RAM (the stacked bars on the RDP page)."""

    session_id: int
    username: str
    state: SessionState
    cpu_pct: float | None = None
    mem_mb: float | None = None
    mem_pct: float | None = None


# ---- Devices ------------------------------------------------------------------------------------


class AntivirusBriefOut(BaseModel):
    # ok / outdated / off; none = the agent reported no antivirus product; not_reported = no security report yet.
    state: AntivirusState
    name: str | None = None
    # none = Windows Defender only (or no product); may_block = another product is on and may block PC Helper.
    # (The device page also has "blocked", which needs the PC's last update result: not loaded for the list.)
    risk: Literal["none", "may_block"] = "none"


class SpecsOut(BaseModel):
    """The list's "PC specs" column: one short line, and the full details for the hover."""

    line: str
    details: list[str] = []


class WindowsActivationOut(BaseModel):
    status: ActivationStatus
    channel: str | None = None  # Retail | OEM | Volume KMS | Volume MAK | Volume KMS host | Evaluation | other


class WindowsActivationDetailOut(WindowsActivationOut):
    status_code: int | None = None  # Windows LicenseStatus 0-6
    product: str | None = None  # e.g. "Windows(R), Professional edition"
    partial_key: str | None = None  # last 5 characters of the product key only


class DataTotalsOut(BaseModel):
    """Bytes received (download) and sent (upload) in a period (app/data_usage.py)."""

    rx_bytes: int
    tx_bytes: int


class DeviceConsentOut(BaseModel):
    """The PC's user agreed once, at install (Orbit Setup): when, the name they typed, the consent text version."""

    at: Ts
    by: str | None
    version: str | None


class DeviceCategoryRef(BaseModel):
    """The device's category (app/device_categories.py): what the PC is used for. market_hours_guard = protected
    during market hours (restart, shutdown, sleep and Windows updates refused while the market is open)."""

    id: int
    name: str
    color: str  # a palette slot: blue | teal | violet | pink | amber | green | orange | slate
    market_hours_guard: bool


class EnrollmentOut(BaseModel):
    """What Orbit Setup (source "setup") or the PC's "Change details" (source "pc") last sent; the room it asked for
    (source "admin": IT chose that room on the Pending page)."""

    source: Literal["setup", "pc", "admin"]
    created_at: Ts
    updated_at: Ts
    branch_name: str | None
    room_name: str | None


class PendingRequestOut(BaseModel):
    """Pending list only (app/setup.py pending_requests): what the PC sent in Orbit Setup ("setup") or the tray's
    "Change details" ("pc"), or what IT chose here since ("admin"): when, the Windows name, the notes and the room it
    asked for. Its name, user, department, asset tag, category and consent are the device's own fields."""

    source: Literal["setup", "pc", "admin"]
    sent_at: Ts
    hostname: str | None
    notes: str | None
    branch_id: int | None
    branch_name: str | None
    room_id: int | None
    room_name: str | None


class DeviceSummary(BaseModel):
    id: int
    hostname: str
    serial: str
    type: DeviceType
    state: DeviceState
    online: OnlineState
    # Request 117: online only through MeshCentral (its monitoring agent, Zabbix, is silent): "Online, monitoring
    # agent missing" in the dashboard (app/orbit_health.py).
    monitoring_missing: bool = False
    internet: InternetState
    health: Health
    branch_id: int | None
    room_id: int | None
    branch_name: str | None
    room_name: str | None
    primary_ip: str | None
    os_name: str | None
    # windows | linux (app/linux.py: the Linux agent's os.family, else the OS name); null = not known yet.
    os_family: Literal["windows", "linux"] | None = None
    logged_in_user: str | None
    uptime_seconds: int | None
    last_seen_at: Ts | None
    last_input_at: Ts | None
    rx_bps: float | None
    tx_bps: float | None
    sessions_count: int | None
    # Logged-in user sessions now (orbit.users, every Windows machine); null = unknown / no agent data.
    users_count: int | None = None
    # Scan-found devices only: printer | windows | camera | network_device | linux | web_device | unknown
    guessed_kind: str | None = None
    # Scan-found devices only: the last network scan that still listed it (a PC's neighbour table may keep an old,
    # unconfirmed entry for days). last_seen_at moves only when a PC confirms it answered (discovery.py).
    discovery_listed_at: Ts | None = None
    # How Orbit learned about the device. "rdp" = agentless PC seen only as an RDP client.
    discovered_by: DiscoveredBy = "agent"
    # server / rdp_server only: the branch whose PCs use it, and the default room for its new clients.
    serves_branch_id: int | None = None
    serves_branch_name: str | None = None
    serves_room_id: int | None = None
    serves_room_name: str | None = None
    # RDP clients: uses servers of two or more branches (flag), and why the placement rule left it where it is.
    rdp_multi_branch: bool = False
    placement_note: str | None = None
    # Pending agent devices whose first report is 15+ minutes late: how long they have waited (minutes), and the
    # approved device with the same name when this looks like its leftover (views.summaries, live 23 Oct 2026).
    first_report_wait_minutes: int | None = None
    leftover_of_id: int | None = None
    leftover_of_name: str | None = None
    # Pending agent devices that replaced an RDP-connected PC record: the room that record had (the Pending
    # page pre-selects it; approval stays manual). See rdp_clients.carried_rooms.
    suggested_room_id: int | None = None
    # False when every IP of the device is in a trading network: "LAN only" is then normal (neutral).
    internet_expected: bool = True
    # Agent devices: Orbit's type guess and why ("Rack chassis, 3 RDP users"). Shown on the Pending page.
    type_guess: DeviceType | None = None
    type_guess_reason: str | None = None
    # Optional device-list columns (orbit.inventory / orbit.security). null = not reported, or not collected for
    # this kind of device (antivirus and windows_activation: Windows devices with the Orbit agent only).
    manufacturer: str | None = None  # brand, e.g. "Dell Inc."
    model: str | None = None
    cpu: str | None = None
    ram_gb: float | None = None
    storage_total_gb: float | None = None  # sum of the fixed disks
    storage_free_gb: float | None = None
    specs: SpecsOut | None = None  # request 161: "Core i5-10400 · 8 GB RAM · 256 GB SSD · Windows 10 Pro"
    antivirus: AntivirusBriefOut | None = None
    windows_activation: WindowsActivationOut | None = None
    # Connected monitors: the EDID count from orbit.inventory, else the most screens any signed-in session reports
    # (orbit.users screens); null = neither is known.
    monitors_count: int | None = None
    # Data used (all traffic of the network cards, agent counters, IST days; app/data_usage.py). null = no data.
    data_today: DataTotalsOut | None = None
    data_7d: DataTotalsOut | None = None  # the last 7 days including today
    data_30d: DataTotalsOut | None = None  # the last 30 days including today
    # The first IST day with data in those 30 days: later than a period's first day = the device's history is
    # shorter than that period (a new PC), so "7 days" / "30 days" really means "since <this day>".
    data_first_day: date | None = None
    # Phase 2b (app/setup.py): details from Orbit Setup or the dashboard. alias = a friendly name shown with the
    # Windows name (hostname stays the Windows name: RDP sessions are matched by it).
    alias: str | None = None
    assigned_user: str | None = None  # who normally uses this PC
    # The person to show next to the PC's name in every table (app/pc_user.py): assigned_user, else the signed-in
    # Windows user, else null. Computed, never stored; the device search matches it.
    user_name: str | None = None
    department: str | None = None
    asset_tag: str | None = None
    consent: DeviceConsentOut | None = None  # null = no consent recorded
    # Pending list only: when the PC asked to join (its newest Orbit Setup enrollment, else when Orbit first saw it).
    requested_at: Ts | None = None
    # What the PC is used for (Admin > Categories); null = no category. Pending: what Orbit Setup asked for.
    category: DeviceCategoryRef | None = None
    # Pending list only (app/access_history.py): the newest request to join. request_code = the install code's NAME
    # (never the code; null = no code); the agent and Orbit Setup versions that sent it (the agent's falls back to the
    # version the device reports now).
    request_code: str | None = None
    request_agent_version: str | None = None
    request_setup_version: str | None = None
    # Pending list only: what the PC sent (T6); null = no Orbit Setup / "Change details" request of its own.
    setup_request: PendingRequestOut | None = None
    # The Orbit agent version (the newest of the Zabbix inventory's and the updater's report; agent_updates.
    # agent_version_of); null = no Orbit agent reported one. The Devices list's "Orbit agent" column and filter.
    agent_version: str | None = None


class DiskOut(BaseModel):
    name: str
    size_gb: float
    free_gb: float
    media: str


class MonitorOut(BaseModel):
    manufacturer: str | None = None
    model: str | None = None
    serial: str | None = None
    year: int | None = None


class InputDeviceOut(BaseModel):
    name: str


class PeripheralsOut(BaseModel):
    keyboards: list[InputDeviceOut] = Field(default_factory=list)
    mice: list[InputDeviceOut] = Field(default_factory=list)


class PrinterOut(BaseModel):
    name: str
    driver: str | None = None
    port: str | None = None
    network: bool = False
    default: bool = False
    shared: bool = False


class WifiOut(BaseModel):
    ssid: str | None = None
    signal_pct: int | None = None
    band: str | None = None
    rx_mbps: float | None = None
    tx_mbps: float | None = None


class NetworkLinkOut(BaseModel):
    kind: Literal["ethernet", "wifi", "both", "none"] = "none"
    wifi: WifiOut | None = None


class HardwareOut(BaseModel):
    manufacturer: str = ""
    model: str = ""
    cpu: str = ""
    cpu_cores: int = 0
    ram_gb: float = 0
    disks: list[DiskOut] = Field(default_factory=list)
    bios_serial: str = ""
    # rack | server | desktop | laptop | vm | other | unknown ("" = not reported by an older agent)
    chassis: str = ""
    # Agent 0.2.4 (app/pc_inventory.py). null = not reported yet (older agent).
    monitors: list[MonitorOut] | None = None
    peripherals: PeripheralsOut | None = None
    printers: list[PrinterOut] | None = None
    network_link: NetworkLinkOut | None = None


class DoctorBackoffOut(BaseModel):
    check: str
    fails: int = 0
    next_at: str | None = None
    detail: str | None = None


class DoctorRepairOut(BaseModel):
    at: str | None = None
    check: str
    ok: bool = True
    detail: str | None = None


class DoctorReportedOut(BaseModel):
    at: str | None = None
    check: str
    detail: str | None = None


class DoctorWmiHangOut(BaseModel):
    """A Windows (WMI) read that did not answer in time on the PC (PC Helper 0.7.8, O139)."""

    at: str | None = None
    collector: str | None = None
    query: str
    seconds: float | None = None
    kind: Literal["hung", "timeout"] = "hung"


class OrbitDoctorOut(BaseModel):
    """What Orbit Doctor (PC Helper 0.7.3+, item orbit.doctor, app/orbit_doctor.py) checked and repaired on the PC.
    null on DeviceDetail = not reported (an older PC Helper)."""

    doctor: bool = False  # false = Orbit Doctor has not run yet
    version: str | None = None
    last_run_at: str | None = None
    last_result: str | None = None
    checks: dict[str, str] = Field(default_factory=dict)
    backoff: list[DoctorBackoffOut] = Field(default_factory=list)
    repairs: list[DoctorRepairOut] = Field(default_factory=list)  # newest first
    reported: list[DoctorReportedOut] = Field(default_factory=list)  # newest first
    remote_stuck: bool = False
    wmi_hangs: list[DoctorWmiHangOut] = Field(default_factory=list)  # newest first
    wmi_hangs_24h: int = 0
    monitor_hung_24h: int = 0  # PC Helper 0.7.9: frozen-monitor restarts in 24 hours
    monitor_hung_last_at: str | None = None
    clock_skew_seconds: float | None = None  # + = the PC clock is behind the Orbit server
    clock_fixed_at: str | None = None
    checked_at: str | None = None
    error: str | None = None


class OsOut(BaseModel):
    name: str = ""
    version: str = ""
    build: str = ""
    install_date: str | None = None
    last_boot_at: str | None = None
    # Linux devices (app/linux.py): family "linux", the kernel ("6.8.0-45-generic") and the desktop environment
    # ("GNOME"; null = none). Windows devices: not sent.
    family: Literal["windows", "linux"] | None = None
    kernel: str | None = None
    desktop: str | None = None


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


class BitlockerVolumeOut(BaseModel):
    drive: str
    protection: Literal["on", "off", "unknown"] = "unknown"
    status: str | None = None  # e.g. "Fully encrypted", "Encrypting"
    method: str | None = None  # e.g. "XTS-AES 128"


class BitlockerOut(BaseModel):
    volumes: list[BitlockerVolumeOut] = Field(default_factory=list)
    system_drive: Literal["on", "off", "unknown"] = "unknown"
    # Why nothing was read: not_installed (no BitLocker on this Windows: counts as off), access_denied, error.
    reason: Literal["not_installed", "access_denied", "error"] | None = None


class LocalAdminOut(BaseModel):
    name: str
    kind: Literal["user", "group"] = "user"
    source: Literal["local", "domain", "azure", "unknown"] = "unknown"  # unknown = a deleted / orphaned account


class ScreenLockOut(BaseModel):
    enabled: bool | None = None
    timeout_seconds: int | None = None
    source: Literal["policy", "user", "none", "unknown"] = "unknown"
    users_checked: int | None = None  # signed-in users whose setting was read (source user / none)
    users_without_lock: int | None = None


class WindowsFirewallOut(BaseModel):
    domain: bool | None = None
    private: bool | None = None
    public: bool | None = None
    active: list[Literal["domain", "private", "public"]] = Field(default_factory=list)  # the profiles in use now


class LinuxUpdatesOut(BaseModel):
    pending_count: int | None = None  # every package update waiting
    security_count: int | None = None  # of those, security fixes (null: the distribution can't tell)
    reboot_required: bool | None = None
    last_upgrade_at: str | None = None
    manager: str | None = None  # apt | dnf | yum | zypper | pacman


class LinuxFirewallOut(BaseModel):
    enabled: bool | None = None
    tool: str | None = None  # ufw | firewalld | nftables | iptables


class LuksVolumeOut(BaseModel):
    device: str | None = None
    mount: str | None = None
    encrypted: bool | None = None


class LuksOut(BaseModel):
    root: Literal["on", "off", "unknown"] = "unknown"  # LUKS under the root file system
    volumes: list[LuksVolumeOut] = Field(default_factory=list)


class OrbitAvExclusionOut(BaseModel):
    """Is Orbit's folder on Windows Security's allowed list (T11, app/orbit_av.py)."""

    state: Literal["yes", "no", "blocked", "off", "no_defender", "unknown", "unsafe"] = "unknown"
    reason: str | None = (
        None  # tamper_protection | policy | not_admin | hidden | skipped | not_tried | removed | owner ...
    )
    paths: list[str] = Field(default_factory=list)  # the safe folders Orbit allowed (never one it refused)
    missing: list[str] = Field(default_factory=list)  # of those, not on the list now
    unsafe: list[str] = Field(
        default_factory=list
    )  # excluded but no longer safe (the next install / update takes it off)
    choice: Literal["on", "off"] | None = None  # the install's choice; null = installed before T11
    set_at: str | None = None


class OrbitAvDefenderOut(BaseModel):
    present: bool = False
    mode: str | None = None  # Normal | Passive Mode | EDR Block Mode | ...
    real_time: bool | None = None
    tamper_protected: bool | None = None


class OrbitAvProductOut(BaseModel):
    name: str
    enabled: bool = False
    up_to_date: bool = True


class OrbitAvDetectionOut(BaseModel):
    at: str | None = None
    event_id: int = 1116  # 1116 found, 1117 action taken
    threat: str | None = None
    action: str | None = None
    path: str | None = None


class OrbitAvChangeOut(BaseModel):
    at: str | None = None
    change: Literal["added", "removed"]
    path: str


class OrbitAvOut(BaseModel):
    """Antivirus versus PC Helper (the agent's orbit.antivirus item). null on SecurityOut = not reported yet."""

    exclusion: OrbitAvExclusionOut = Field(default_factory=OrbitAvExclusionOut)
    defender: OrbitAvDefenderOut | None = None
    other_av: list[OrbitAvProductOut] = Field(default_factory=list)
    detections: list[OrbitAvDetectionOut] = Field(default_factory=list)  # newest first, last 30 days
    exclusion_changes: list[OrbitAvChangeOut] = Field(default_factory=list)
    events: str | None = None  # the Defender log: ok | missing | denied | error
    collected_at: str | None = None


class SecurityOut(BaseModel):
    antivirus: AntivirusOut | None = None
    windows_update: WindowsUpdateOut | None = None
    # Agent 0.2.4 (app/pc_inventory.py). null = not reported yet (older agent); local_admins null with the others
    # present = the agent could not read the group.
    bitlocker: BitlockerOut | None = None
    local_admins: list[LocalAdminOut] | None = None
    screen_lock: ScreenLockOut | None = None
    firewall: WindowsFirewallOut | None = None
    # Linux agent (app/linux.py): pending package updates, the firewall, LUKS disk encryption. null = not reported.
    # local_admins holds the sudo / wheel members there.
    linux_updates: LinuxUpdatesOut | None = None
    linux_firewall: LinuxFirewallOut | None = None
    luks: LuksOut | None = None
    # T11 (Windows agent, orbit.antivirus): Orbit on Windows Security's allowed list, other antivirus, detections.
    orbit_av: OrbitAvOut | None = None


RiskSeverity = Literal["critical", "warning", "info"]
SecurityIssueKind = Literal[
    "antivirus_off",
    "antivirus_outdated",
    "updates_pending",
    "windows_not_activated",
    "risky_port",
    "risky_software",
    "disk_low",
    # Security status from agent 0.2.4 (risk.status_issues)
    "disk_not_encrypted",
    "screen_lock_off",
    "firewall_off",
    "too_many_admins",
    # Phase 3: an enforced restriction found changed on the PC (risk.restriction_issues)
    "restriction_drift",
]


class RiskyPortOut(BaseModel):
    proto: Literal["tcp", "udp"]
    port: int
    address: str
    process: str
    name: str
    severity: RiskSeverity
    reason: str
    fix: str


class RiskySoftwareOut(BaseModel):
    """An installed program that matches a risky-software rule (risk.SOFTWARE_RULES)."""

    name: str  # as installed, e.g. "UltraViewer 6.6"
    version: str = ""
    rule: str  # e.g. "UltraViewer"
    category: Literal["remote_control", "torrent", "game"]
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
    # Linux devices among `devices`: they count only in the rules that apply to them (updates, disk encryption,
    # firewall, admins, ports, software, disks), never in antivirus, Windows activation or screen lock.
    linux: int = 0


class AntivirusCount(BaseModel):
    ok: int
    off: int
    outdated: int
    unknown: int


class UpdatesCount(BaseModel):
    up_to_date: int
    pending: int
    unknown: int


class ActivationCount(BaseModel):
    licensed: int
    not_licensed: int  # unlicensed, grace period or notification
    unknown: int  # not reported yet (older agent) or the check failed


class RiskyPortGroupOut(BaseModel):
    port: int
    proto: Literal["tcp", "udp"]
    name: str
    severity: RiskSeverity
    device_count: int


class FleetIssueOut(SecurityIssueOut):
    device_id: int
    hostname: str
    user_name: str | None = None  # the person at the PC (request 103)
    branch_name: str | None
    room_name: str | None


class SecurityFleetOut(BaseModel):
    as_of: Ts
    totals: SecurityTotals
    antivirus: AntivirusCount
    updates: UpdatesCount
    activation: ActivationCount
    risky_ports: list[RiskyPortGroupOut]
    issues: list[FleetIssueOut]


class MeshLinkOut(BaseModel):
    """Remote control through MeshCentral (app/remote.py mesh_link). linked: the device's own Orbit agent reported
    its MeshCentral node id; node_seen: MeshCentral lists that node (last sync); online: its MeshCentral agent is
    connected (null while not seen); reason: why a remote session can't start now, in plain English (null = it can)."""

    linked: bool = False
    node_seen: bool = False
    online: bool | None = None
    reason: str | None = None
    # O78: Orbit started a few minutes ago and hasn't read MeshCentral's list again: "checking remote control…"
    # instead of "not connected" (online stays False: nothing can start yet).
    checking: bool = False


class RemoteOut(BaseModel):
    mesh_node_id: str | None
    rdp_address: str | None
    mesh: MeshLinkOut = Field(default_factory=MeshLinkOut)


# The remote-control link state (app/remote_link.py, T7).
RemoteLinkState = Literal["ok", "offline", "unknown_node", "no_mesh_agent", "other_server", "blocked", "not_reported"]
# Is an antivirus the cause? yes: a Defender detection of the MeshCentral agent; likely: its program file is gone
# while its service is still installed; no: the PC's report shows no sign of it; unknown: no report (older agent).
AntivirusCause = Literal["yes", "likely", "no", "unknown"]
MeshRepairStatus = Literal["requested", "sent", "done", "failed", "refused", "expired"]


class MeshAgentReportOut(BaseModel):
    """What the PC's Orbit agent (T7 agents) reports about its MeshCentral agent (agent/collectors/MeshAgentStatus.ps1).
    service: running / stopped / starting / stopping / paused / missing / unknown. msh: its settings file was read.
    server_ours: its .msh names Orbit's MeshCentral (mesh.orbit); group_ours: its device group is one of Orbit's
    (null = can't tell). reachable: a TCP connect from the PC to checked_host:checked_port worked (null = not checked).
    skipped: the PC was installed without MeshCentral on purpose (-SkipMesh)."""

    service: str = "unknown"
    start_type: str | None = None
    exe: bool = False
    msh: bool = False
    server_host: str | None = None
    server_port: int | None = None
    server_ours: bool | None = None
    group_ours: bool | None = None
    checked_host: str | None = None
    checked_port: int | None = None
    reachable: bool | None = None
    defender_threat: str | None = None
    defender_at: str | None = None
    defender_action: str | None = None
    skipped: bool = False
    checked_at: str | None = None


class MeshRepairOut(BaseModel):
    """The last "Repair remote control" of this device (app/mesh_repair.py): asked by an admin, sent to the PC by its
    updater's next check-in (every 15 minutes), then done / failed / refused as the PC reports it."""

    status: MeshRepairStatus
    requested_at: Ts
    requested_by: str
    sent_at: Ts | None = None
    finished_at: Ts | None = None
    detail: str | None = None
    # "Replace anyway": the admin chose to replace a MeshCentral agent of unknown origin (no readable .msh).
    replace_unknown: bool = False
    # A Trading PC during market hours: the PC gets the repair only after this close time ("15:30"); null = no wait.
    waits_for_close: str | None = None


class RemoteLinkOut(BaseModel):
    """Can remote control (remote sessions, files, screenshots, power) reach this device through MeshCentral, and if
    not, why and what to do, in plain English (app/remote_link.py). broken: it should work on this device but doesn't
    (Devices filter "Remote control broken", the Alerts rule pc.remote_link). applies: false for devices remote
    control never serves (switches, printers, devices without the Orbit agent)."""

    state: RemoteLinkState
    reason: str | None = None
    fix: str | None = None
    antivirus: AntivirusCause = "unknown"
    antivirus_note: str | None = None  # the answer in plain words ("Can't tell: Quick Heal is the active antivirus...")
    broken: bool = False
    applies: bool = True
    report: MeshAgentReportOut | None = None
    # "Repair remote control" (devices.manage + remote.control): offered now, else why not (null = nothing to repair).
    can_repair: bool = False
    repair_blocker: str | None = None
    # No readable .msh: Orbit can't tell whose MeshCentral agent it is; only "Replace anyway" (with a warning) remains.
    can_replace_unknown: bool = False
    repair: MeshRepairOut | None = None
    # O78: Orbit started a few minutes ago and is still reading MeshCentral's list: "checking remote control…" (not
    # broken, no alert) instead of "not connected".
    checking: bool = False


LogonEventKind = Literal["logon", "logoff", "failed", "lock", "unlock"]


class LogonSessionOut(BaseModel):
    """The Remote Desktop session a logon event happened in: its client PC (null fields when that is unclear)."""

    client_name: str | None = None
    client_ip: str | None = None
    client_device_id: int | None = None


class LogonEventOut(BaseModel):
    id: int
    at: Ts
    event: LogonEventKind
    username: str
    domain: str | None
    logon_type: int | None
    logon_type_label: str | None
    source_ip: str | None
    # The other machine the logon came from (never the device itself); source_device_id when Orbit knows it.
    source_host: str | None
    source_device_id: int | None = None
    # A Remote Desktop logon that only reconnected to an existing session (its check logon ended at once).
    reconnect: bool = False
    # Reconnects of the same user within 60 s of each other are one row (the last one): how many, and the first's time.
    repeat_count: int = 1
    first_at: Ts | None = None
    # An interactive logon that ended within 2 s while the user already had a session there: Windows checked a
    # password (UAC, an app asking for it). Nobody signed in, so it never counts as a login.
    password_check: bool = False
    # A failed console-type logon without a source while the user had a Remote Desktop session on that machine:
    # almost certainly a wrong password on that session's lock screen ("Failed unlock").
    in_rdp_session: LogonSessionOut | None = None
    device_id: int
    hostname: str
    user_name: str | None = None  # the person at the PC (request 103); `username` is who logged on
    branch_name: str | None
    room_name: str | None


class LogonList(BaseModel):
    items: list[LogonEventOut]
    total: int


class DeviceRefOut(BaseModel):
    id: int
    hostname: str


class SwitchPortOut(BaseModel):
    index: int
    name: str
    alias: str
    admin_up: bool
    oper_up: bool
    speed_mbps: int | None
    rx_bps: float | None
    tx_bps: float | None
    errors_in: float | None  # errors per second
    errors_out: float | None
    macs: list[str]
    uplink: bool  # > 3 MACs, or an LLDP neighbour that is a switch
    neighbor: str | None  # LLDP neighbour system name
    connected_device: DeviceRefOut | None


class SwitchOut(BaseModel):
    model: str | None
    uptime_seconds: int | None
    ports: list[SwitchPortOut]


class SwitchPortRefOut(BaseModel):
    switch_id: int
    switch_name: str
    port_name: str


class ReplacedByOut(BaseModel):
    id: int
    hostname: str
    discovered_by: DiscoveredBy


# os_family: the device reports another OS family than Orbit keeps (app/os_family.py, security review C10).
IdentityClaimKind = Literal["zabbix_host", "mesh_node", "os_family"]


class IdentityClaimOut(BaseModel):
    """Another agent that claims to be this device (security review D1), waiting for an admin's decision.
    zabbix_host: a second Zabbix host reports this device's key (critical). mesh_node: a different MeshCentral
    node id was reported (warning). Nothing from the claim is applied until an admin accepts it."""

    id: int
    kind: IdentityClaimKind
    severity: Literal["critical", "warning"]
    host_id: str | None  # the other Zabbix host (mesh_node: the host that reported the new node id)
    host_name: str | None
    bound_host_id: str | None  # the Zabbix host the device is linked to now
    bound_host_name: str | None
    ips: list[str] = Field(default_factory=list)  # the other host's IPv4 addresses
    agent_version: str | None = None
    mesh_node_id: str | None = None  # the claimed MeshCentral node id
    current_mesh_node_id: str | None = None
    first_seen_at: Ts
    last_seen_at: Ts | None = None  # the other host's last agent report
    os_family: Literal["windows", "linux"] | None = None  # os_family: the reported family
    current_os_family: Literal["windows", "linux"] | None = None  # os_family: the family Orbit keeps now
    # Request 122: a second PC reports through this device's own Zabbix host with other hardware: "split" applies.
    second_pc: bool = False


class IdentityResolveIn(BaseModel):
    """keep = ignore the claim for good; move = link the device to the other Zabbix host (a real rename or
    reinstall); accept_mesh = use the claimed MeshCentral node id; accept_os = use the reported OS family (keep pins
    the current one); split = "These are 2 different PCs" (request 122: the second PC on the same Zabbix host becomes
    its own device on Pending). claim_id is needed when several claims fit."""

    action: Literal["keep", "move", "accept_mesh", "accept_os", "split"]
    claim_id: int | None = None


class AvRiskOut(BaseModel):
    """Request 139: the antivirus on this PC and what it may do to PC Helper."""

    name: str
    known_product_id: str | None = None
    third_party: bool = True
    risk: Literal["none", "may_block", "blocked"] = "may_block"
    seen_at: Ts | None = None
    last_error: str | None = None


class DeviceDetail(DeviceSummary):
    av_risk: AvRiskOut | None = None  # null = no antivirus reported
    windows_activation: WindowsActivationDetailOut | None = None  # the list's {status, channel} plus the details
    hardware: HardwareOut
    os: OsOut
    ips: list[IpOut]
    open_ports: list[PortOut]
    software: list[SoftwareOut]
    security: SecurityOut
    risky_ports: list[RiskyPortOut] = Field(default_factory=list)
    risky_software: list[RiskySoftwareOut] = Field(default_factory=list)
    security_issues: list[SecurityIssueOut] = Field(default_factory=list)
    # Open RDP sessions on this machine and those it opened on other machines.
    sessions: list[RdpSessionOut]
    # The latest 20 ended ones of both kinds.
    session_history: list[RdpSessionOut] = Field(default_factory=list)
    # An RDP host: an RDP server or shared PC, or a PC / server that hosts sessions from other machines now.
    session_host: bool = False
    # Everyone logged in on this machine now, busiest first (orbit.users). users_totals null = no fresh data.
    users: list[DeviceUserOut] = Field(default_factory=list)
    users_totals: UsersTotalsOut | None = None
    last_logons: list[LogonEventOut] = Field(default_factory=list)
    remote: RemoteOut
    # Why remote control works or not, and the repair (T7). null from code paths that don't fill it.
    remote_link: RemoteLinkOut | None = None
    zabbix_host_id: str | None
    agent_version: str | None
    notes: str | None
    switch: SwitchOut | None = None  # type=switch only
    connected_switch_port: SwitchPortRefOut | None = None  # the managed switch port this device is plugged into
    # True when the user sees this server only because it serves one of their branches (read-only).
    view_only: bool = False
    # Retired devices: when, and (an RDP-connected PC record whose PC got the agent) the device that replaced it.
    retired_at: Ts | None = None
    replaced_by: ReplacedByOut | None = None
    # Open identity claims (another agent says it is this device), newest first. Empty = nothing to decide.
    identity_claims: list[IdentityClaimOut] = Field(default_factory=list)
    # Phase 2b: what Orbit Setup (or the PC's "Change details") last sent for this PC; null = none.
    enrollment: EnrollmentOut | None = None
    # Can Orbit wake it again after a Sleep (app/wake.py, agent item orbit.power); null = not a PC or server with the
    # agent.
    wake: WakeReadinessOut | None = None
    # Request 142: Orbit Doctor's last report (PC Helper 0.7.3+); null = not reported.
    orbit_doctor: OrbitDoctorOut | None = None


class DeviceList(BaseModel):
    items: list[DeviceSummary]
    total: int
    as_of: Ts


class PendingList(BaseModel):
    items: list[DeviceSummary]
    total: int


AccessEvent = Literal[
    "requested",
    "rejoined",
    "setup_rerun",
    "found",
    "approved",
    "rejected",
    "retired",
    "restored",
    "purged",
    "added",
]


class AccessHistoryOut(BaseModel):
    """One row of a device's lifetime access history (app/access_history.py). install_code is the code's NAME, never
    the code. hostname: the device's name at that time. actor "Orbit (automatic)": a change Orbit made by itself (the
    reason is the note). source_ip: null for users without audit.view. backfilled = made from older records when the
    history started (migration 0027)."""

    id: int
    at: Ts
    event: AccessEvent
    hostname: str
    install_code: str | None
    agent_version: str | None
    setup_version: str | None
    source_ip: str | None
    actor: str | None
    note: str | None
    backfilled: bool


class AccessHistoryList(BaseModel):
    items: list[AccessHistoryOut]  # newest first, at most 500
    total: int  # every row of the device's history


class MetricsOut(BaseModel):
    metric: str
    unit: str
    points: list[tuple[Ts, float]]


class ApproveIn(BaseModel):
    # Optional when the device asked for a room in Orbit Setup (that room is then used).
    room_id: int | None = None
    type: DeviceType | None = None
    # Optional name shown in Orbit (e.g. "HO-R1-PRN02" for a printer the scan found as "192.168.5.201").
    hostname: str | None = Field(default=None, min_length=1, max_length=128)
    # The device category (Admin > Categories). Missing = keep the one chosen in Orbit Setup; null = no category.
    category_id: int | None = None


class IgnoredDeviceOut(BaseModel):
    """A scan-found device an admin chose to ignore: hidden from Pending, and the scan keeps it hidden."""

    id: int
    hostname: str
    primary_ip: str | None
    guessed_kind: str | None
    ignored_at: Ts | None
    ignored_by: str | None
    last_seen_at: Ts | None


class IgnoredList(BaseModel):
    items: list[IgnoredDeviceOut]
    total: int


class ApproveBulkIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=1000)
    room_id: int | None = None
    use_naming_rule: bool = False
    # Each device goes to the room it asked for in Orbit Setup (after the naming rule, before room_id).
    use_requested_room: bool = False
    # Optional type per device id (the Pending page's type select); ids not listed keep their type.
    types: dict[int, DeviceType] | None = None
    # Optional category per device id (the Pending page's category select; null = no category); ids not listed keep
    # the one chosen in Orbit Setup.
    categories: dict[int, int | None] | None = None


class SkippedOut(BaseModel):
    id: int
    reason: str


class ApproveBulkOut(BaseModel):
    approved: int
    skipped: list[SkippedOut]


class SwitchSnmpIn(BaseModel):
    """SNMP settings for a switch added from Orbit (zabbix mode). Secrets go to Zabbix as secret
    host macros and are never stored in Orbit's database or audit log. Empty fields fall back to
    the template macros ({$SNMP_COMMUNITY} etc.)."""

    version: Literal["2c", "3"] = "2c"
    community: str | None = Field(default=None, max_length=64)
    security_name: str | None = Field(default=None, max_length=64)
    auth_protocol: Literal["md5", "sha1", "sha224", "sha256", "sha384", "sha512"] = "sha256"
    auth_passphrase: str | None = Field(default=None, max_length=128)
    # aes256c = AES-256 with the Cisco key extension (FortiOS "aes256cisco").
    priv_protocol: Literal["des", "aes128", "aes192", "aes256", "aes256c"] = "aes128"
    priv_passphrase: str | None = Field(default=None, max_length=128)
    port: int = Field(default=161, ge=1, le=65535)
    # Optional vendor template, e.g. "Cisco IOS by SNMP". Replaces the generic one.
    vendor_template: str | None = Field(default=None, max_length=128)


class DeviceCreateIn(BaseModel):
    hostname: str = Field(min_length=1, max_length=128)
    type: DeviceType
    ip: str = Field(min_length=1, max_length=64)
    room_id: int
    serial: str | None = Field(default=None, max_length=128)
    notes: str | None = None
    snmp: SwitchSnmpIn | None = None  # type=switch only


class PendingRequestIn(BaseModel):
    """PATCH /devices/{id}/request: IT changes a waiting PC's request before approving it. Only the fields sent change
    (empty or null clears a text field). room_id: the room "Approve to the requested room" uses. category_id: null =
    no category."""

    alias: str | None = Field(default=None, max_length=64)
    assigned_user: str | None = Field(default=None, max_length=120)
    department: str | None = Field(default=None, max_length=80)
    asset_tag: str | None = Field(default=None, max_length=64)
    notes: str | None = Field(default=None, max_length=2000)
    room_id: int | None = None
    category_id: int | None = None


class DevicePatchIn(BaseModel):
    hostname: str | None = Field(default=None, min_length=1, max_length=128)
    type: DeviceType | None = None
    room_id: int | None = None
    notes: str | None = None
    # server / rdp_server only. null clears; a new branch without serves_room_id clears the room.
    serves_branch_id: int | None = None
    serves_room_id: int | None = None
    # Phase 2b details (app/setup.py LIMITS). Empty or null clears.
    alias: str | None = Field(default=None, max_length=64)
    assigned_user: str | None = Field(default=None, max_length=120)
    department: str | None = Field(default=None, max_length=80)
    asset_tag: str | None = Field(default=None, max_length=64)
    # The device category (Admin > Categories); null = no category. Taking "protected during market hours" away from
    # a device needs "Confirm it's you" and the Power control right (app/device_categories.py).
    category_id: int | None = None


class ServesRuleIn(BaseModel):
    dry_run: bool = True


class ServesRuleMove(BaseModel):
    id: int
    hostname: str
    from_label: str | None
    to_room_id: int
    to_label: str
    rule: Literal["naming", "server", "general"]
    multi_branch: bool


class ServesRuleStay(BaseModel):
    id: int
    hostname: str
    reason: str  # the note shown to the admin, e.g. "Connects to S1 (serves Branch 1) — choose a room"
    multi_branch: bool


class ServesRuleOut(BaseModel):
    moves: list[ServesRuleMove]
    stay_pending: list[ServesRuleStay]
    applied: bool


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
    # Per-user share of CPU and RAM, busiest CPU first (empty without fresh orbit.users data).
    user_loads: list[UserLoadOut] = Field(default_factory=list)
    mem_total_mb: float | None = None


class RdpServerList(BaseModel):
    items: list[RdpServerOut]
    as_of: Ts


# ---- Lines ----------------------------------------------------------------------------------------


class StaticIpCheckOut(BaseModel):
    ip: str
    outside_ok: bool | None
    latency_ms: float | None


class MarketHoursModel(BaseModel):
    """Trading session in IST, e.g. {"start": "09:00", "end": "15:30", "days": [0,1,2,3,4]} (0 = Monday)."""

    start: str = Field(pattern=r"^\d{2}:\d{2}$")
    end: str = Field(pattern=r"^\d{2}:\d{2}$")
    days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4], max_length=7)
    # The close while US daylight saving is off (MCX: "23:55", early November to mid March); null = `end` all year.
    winter_end: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")


class ProbeCheckOut(BaseModel):
    """One probe IP (gateway / exchange-side IP) of a trading line."""

    ip: str
    ok: bool | None  # null = no data yet
    latency_ms: float | None  # average round trip
    max_ms: float | None = None
    loss_pct: float | None
    source: Literal["server", "agent", "demo"] | None = None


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
    # Trading lines (kind "exchange"); for other kinds: null / empty.
    member: str | None = None  # trading member / broker network, e.g. "Share India"
    segments: list[Segment] = Field(default_factory=list)  # exchanges carried, e.g. ["NSE", "BSE", "MCX"]
    probe_ips: list[str] = Field(default_factory=list)
    latency_threshold_ms: int | None = None  # effective limit (default 50)
    market_hours: MarketHoursModel | None = None  # effective hours (union of the segments when not set)
    market_hours_custom: bool = False  # true when the line has its own hours
    market_open: bool | None = None
    pair_group: str | None = None  # effective group key (default: the member)
    pair_role: PairRole | None = None
    check_method: CheckMethod | None = None  # who pings the probe IPs
    check_device_id: int | None = None  # agent method: the checker PC / server
    check_device_name: str | None = None
    probe_checks: list[ProbeCheckOut] = Field(default_factory=list)
    market_uptime_today_pct: float | None = None  # today's session so far; null before the open / no data
    market_uptime_30d_pct: float | None = None  # market hours of the last 30 days only


class LinePairOut(BaseModel):
    """A redundant group of trading lines, e.g. Share India over Tata (primary) and Airtel (backup).
    A group may have one line (e.g. a BSE colo line)."""

    group: str
    member: str | None
    segments: list[Segment]
    label: str
    state: PairState
    title: str
    line_ids: list[int]
    market_open: bool


class LineList(BaseModel):
    items: list[LineOut]
    pairs: list[LinePairOut] = Field(default_factory=list)
    as_of: Ts


class LineIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: LineKindIn
    isp: str = Field(default="", max_length=120)
    circuit_id: str | None = Field(default=None, max_length=120)
    speed_mbps: int | None = Field(default=None, ge=0)
    branch_id: int | None = None
    gateway_ip: str | None = Field(default=None, max_length=64)
    static_ips: list[str] = Field(default_factory=list)
    firewall_id: int | None = None
    firewall_port: str | None = Field(default=None, max_length=40)
    support_phone: str | None = Field(default=None, max_length=40)
    member: str | None = Field(default=None, max_length=80)
    segments: list[Segment] = Field(default_factory=list, max_length=4)
    probe_ips: list[str] = Field(default_factory=list, max_length=8)
    latency_threshold_ms: int | None = Field(default=None, ge=1, le=10000)
    market_hours: MarketHoursModel | None = None
    pair_group: str | None = Field(default=None, max_length=40)
    pair_role: PairRole | None = None
    check_method: CheckMethod | None = None
    check_device_id: int | None = None


class LinePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    kind: LineKindIn | None = None
    isp: str | None = Field(default=None, max_length=120)
    circuit_id: str | None = Field(default=None, max_length=120)
    speed_mbps: int | None = Field(default=None, ge=0)
    branch_id: int | None = None
    gateway_ip: str | None = Field(default=None, max_length=64)
    static_ips: list[str] | None = None
    firewall_id: int | None = None
    firewall_port: str | None = Field(default=None, max_length=40)
    support_phone: str | None = Field(default=None, max_length=40)
    member: str | None = Field(default=None, max_length=80)
    segments: list[Segment] | None = Field(default=None, max_length=4)
    probe_ips: list[str] | None = Field(default=None, max_length=8)
    latency_threshold_ms: int | None = Field(default=None, ge=1, le=10000)
    market_hours: MarketHoursModel | None = None
    pair_group: str | None = Field(default=None, max_length=40)
    pair_role: PairRole | None = None
    check_method: CheckMethod | None = None
    check_device_id: int | None = None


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
    # Whether SNMP settings / an API login are saved. The values themselves are never returned.
    snmp_saved: bool = False
    api_saved: bool = False
    # Why SNMP / the API isn't connected, one plain line each with what to ask the firewall team for.
    # null when it works, isn't set up, or (API) hasn't been tested since the backend started.
    snmp_error: str | None = None
    api_error: str | None = None


class SyslogIntakeOut(BaseModel):
    """The syslog receiver in the window (app/firewalls/intake.py; docs/security-review.md C6)."""

    received: int
    over_limit: int  # over the per-firewall or total rate limit: written nowhere
    dropped: int  # a full queue
    last_sample_at: Ts | None  # syslog-ng's last counters (every 5 minutes)


class TrapIntakeOut(BaseModel):
    """The SNMP trap receiver in the window (infra/snmptraps/orbit-trap-limit.sh)."""

    received: int
    passed: int  # handed to Zabbix
    too_large: int
    over_limit: int
    log_full: int


class LogIntakeOut(BaseModel):
    window_hours: int
    syslog: SyslogIntakeOut | None  # None: no counters (the receiver isn't running)
    traps: TrapIntakeOut | None


class FirewallList(BaseModel):
    items: list[FirewallOut]
    as_of: Ts
    intake: LogIntakeOut | None = None  # None: no receiver counters at all (demo mode, or nothing set up)


class FirewallIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    brand: FirewallBrand
    model: str | None = Field(default=None, max_length=80)
    mgmt_ip: str = Field(min_length=1, max_length=64)
    branch_id: int | None = None
    snmp: dict[str, Any] = Field(default_factory=dict)
    # Read-only API login: FortiGate REST API token, or the Sophos API admin's password (+ api_username).
    api_token: str | None = Field(default=None, max_length=512)
    api_username: str | None = Field(default=None, max_length=64)
    api_port: int | None = Field(default=None, ge=1, le=65535)
    # SHA-256 fingerprint of a self-signed HTTPS certificate to pin (hex, colons allowed).
    api_cert_sha256: str | None = Field(default=None, max_length=200)


class FirewallPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    model: str | None = Field(default=None, max_length=80)
    mgmt_ip: str | None = Field(default=None, min_length=1, max_length=64)
    branch_id: int | None = None
    snmp: dict[str, Any] | None = None
    api_token: str | None = Field(default=None, max_length=512)
    api_username: str | None = Field(default=None, max_length=64)
    api_port: int | None = Field(default=None, ge=1, le=65535)
    api_cert_sha256: str | None = Field(default=None, max_length=200)


class FirewallTestOut(BaseModel):
    snmp_ok: bool
    api_ok: bool
    message: str
    firmware: str | None = None
    model: str | None = None
    # The SNMP and API parts of `message` (null in demo mode, where `message` says so).
    snmp_message: str | None = None
    api_message: str | None = None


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
    purpose: NetworkPurpose = "office"
    devices_total: int
    devices_online: int
    # Online devices in this network that report "LAN only" (a hint that it may be a trading LAN).
    devices_lan_only: int = 0


class PurposeUsageOut(BaseModel):
    """Where networks of one purpose are used: how many networks and (distinct) devices."""

    purpose: NetworkPurpose
    networks: int
    devices: int
    devices_online: int


class UplinkLoadOut(BaseModel):
    port: str
    bps: float
    pct: float | None  # of the link speed; None when the speed is unknown


class NetSwitchOut(BaseModel):
    """One switch card of the Network devices page. `managed` = Orbit reads its ports over SNMP."""

    id: int
    name: str
    ip: str | None
    online: OnlineState
    managed: bool
    model: str | None
    firmware: str | None
    uptime_seconds: int | None
    ports_total: int
    ports_up: int
    error_ports: int
    busiest_uplink: UplinkLoadOut | None
    ports: list[SwitchPortOut]


class NetRouterOut(BaseModel):
    """A firewall / router with a known management IP. `gateway_for` = networks that list its IP as gateway."""

    id: int
    name: str
    ip: str
    brand: FirewallBrand
    model: str | None
    firmware: str | None
    online: OnlineState
    health: Health
    uptime_seconds: int | None
    cpu_pct: float | None
    mem_pct: float | None
    wan_up: int
    wan_total: int
    gateway_for: list[str]


class InferredSwitchOut(BaseModel):
    """An unmanaged switch Orbit infers from a managed switch's port that learns many MACs and has no LLDP neighbour."""

    via_switch_id: int
    via_switch_name: str
    via_port: str
    mac_count: int
    devices_known: int


class GatewayNotAddedOut(BaseModel):
    ip: str
    networks: list[str]
    devices: int  # visible PCs that report this gateway


class NetDevicesSummaryOut(BaseModel):
    switches_up: int
    switches_down: int
    routers_up: int
    routers_down: int
    ports_with_errors: int
    unmanaged: int  # manual switches without SNMP data + inferred ones


class NetDevicesOut(BaseModel):
    summary: NetDevicesSummaryOut
    switches: list[NetSwitchOut]
    routers: list[NetRouterOut]
    inferred: list[InferredSwitchOut]
    gateways_not_added: list[GatewayNotAddedOut]
    has_snmp_data: bool
    as_of: Ts


class NetworkList(BaseModel):
    items: list[NetworkOut]
    purposes: list[PurposeUsageOut] = Field(default_factory=list)


class NetworkIn(BaseModel):
    cidr: str = Field(max_length=64)
    name: str | None = Field(default=None, max_length=120)
    source: Literal["firewall", "manual", "agent"] = "manual"
    firewall_id: int | None = None
    branch_id: int | None = None
    room_id: int | None = None
    gateway: str | None = Field(default=None, max_length=64)
    vlan: int | None = Field(default=None, ge=1, le=4094)
    # Default: "unknown" for source=agent (the admin sets it), else "office".
    purpose: NetworkPurpose | None = None


class NetworkPatch(BaseModel):
    cidr: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=120)
    firewall_id: int | None = None
    branch_id: int | None = None
    room_id: int | None = None
    gateway: str | None = Field(default=None, max_length=64)
    vlan: int | None = Field(default=None, ge=1, le=4094)
    purpose: NetworkPurpose | None = None


# ---- Audit / health ---------------------------------------------------------------------------


class AuditOut(Out):
    id: int
    at: Ts
    user_id: int | None
    username: str
    action: str
    target_type: str | None
    target_id: int | None
    # The target's name now (a username, a device's host name; the approved devices of a bulk approval).
    target_name: str | None = None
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


# ---- Phase 2: screenshots (req 17) ------------------------------------------------------------


class ScreenshotOut(BaseModel):
    id: int
    job_id: int | None
    session_id: int | None
    username: str | None
    taken_at: Ts
    taken_by: str | None
    width: int
    height: int
    size_bytes: int
    mime: str


class ScreenshotJobOut(BaseModel):
    id: int
    status: Literal["queued", "running", "done", "cancelled"]
    target_status: Literal["queued", "waiting", "running", "ok", "failed", "refused", "skipped", "cancelled", "expired"]
    reason: str | None = None
    taken: int  # pictures uploaded so far for this job
    # The PC's notes on sessions it could not capture, e.g. "session 1: could not capture the screen (lock screen or
    # secure desktop)" or "session 3: disconnected, no picture". Empty when every session was captured.
    skipped: list[str] = Field(default_factory=list)


class ScreenshotListOut(BaseModel):
    as_of: Ts
    items: list[ScreenshotOut]
    # Only when a job_id was asked for: the status of that take, so the UI can wait for it.
    job: ScreenshotJobOut | None = None


class TakeScreenshotOut(BaseModel):
    job_id: int


# ---- Phase 2: disk health (req 28) ------------------------------------------------------------

DiskHealthState = Literal["ok", "warning", "critical", "unknown"]


class DiskHealthOut(BaseModel):
    model: str | None
    serial: str | None = None
    size_gb: float | None
    media: str | None
    health: str  # healthy | warning | unhealthy | unknown (as Windows reports it)
    state: DiskHealthState  # Orbit's overall state for this disk
    temperature_c: int | None = None
    wear_pct: int | None = None
    power_on_hours: int | None = None
    reasons: list[str] = Field(default_factory=list)


class DeviceDiskHealthOut(BaseModel):
    device_id: int
    state: DiskHealthState
    has_data: bool  # the agent (0.2.3+) reported disk health for this device
    needs_agent: bool  # true when there is no disk-health data yet (older agent or no agent)
    disks: list[DiskHealthOut] = Field(default_factory=list)


class FleetDiskOut(BaseModel):
    device_id: int
    hostname: str
    user_name: str | None = None  # the person at the PC (request 103)
    branch_name: str | None = None
    room_name: str | None = None
    state: DiskHealthState
    disks: list[DiskHealthOut] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)  # the worst reasons across this device's disks


class DiskHealthTotals(BaseModel):
    devices: int  # devices checked (approved agent devices in scope)
    warning: int
    critical: int
    needs_agent: int


class FleetDiskHealthOut(BaseModel):
    as_of: Ts
    totals: DiskHealthTotals
    items: list[FleetDiskOut]  # only the devices that need attention (warning or critical)
