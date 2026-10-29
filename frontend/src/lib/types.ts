// Types mirror docs/api-contract.md exactly. Change the contract first, then this file.
import type { WakeReadiness } from './wake'

export type DeviceType =
  | 'pc'
  | 'server'
  | 'rdp_server'
  | 'shared_pc'
  | 'rdp_client'
  | 'firewall'
  | 'switch'
  | 'printer'
  | 'other'
  | 'unknown'
export type DeviceState = 'pending' | 'approved' | 'retired'
export type DiscoveredBy = 'agent' | 'scan' | 'manual' | 'rdp'
export type OnlineState = 'online' | 'offline' | 'unknown'
export type InternetState = 'internet_ok' | 'lan_only' | 'offline' | 'unknown'
/** Where a network is used. Only `trading` means "no internet expected" (a device on trading networks only). */
export type NetworkPurpose = 'trading' | 'internet' | 'office' | 'branch' | 'management' | 'unknown'
export type Health = 'ok' | 'warning' | 'critical' | 'unknown'
export type SessionState = 'active' | 'idle' | 'disconnected'
/** exchange = trading line (leased circuit to a trading member / exchange network); internet = internet leased line (was "leased"); broadband. */
export type LineKind = 'exchange' | 'internet' | 'broadband'
export type LineState = 'up' | 'degraded' | 'down' | 'unknown'
export type FirewallBrand = 'fortigate' | 'sophos'
export type Role = 'super_admin' | 'staff'
export type Permission =
  | 'devices.view'
  | 'devices.manage'
  | 'rdp.view'
  | 'lines.view'
  | 'firewalls.view'
  | 'networks.view'
  | 'remote.view'
  | 'remote.control'
  | 'remote.screenshot'
  | 'power.control'
  | 'scripts.run'
  | 'software.install'
  | 'devices.install'
  | 'power.schedule'
  | 'messages.send'
  | 'updates.install'
  | 'reports.work_hours'
  | 'reports.app_usage'
  | 'reports.compliance'
  | 'reports.clipboard'
  | 'restrictions.view'
  | 'restrictions.assign'
  | 'restrictions.unlock'
  | 'firewall.control'
  | 'audit.view'
  | 'alerts.view'
  | 'alerts.manage'
  | 'placement.view'
  | 'placement.manage'

export type Ts = string

export interface Paged<T> {
  items: T[]
  total: number
  as_of?: Ts
}

export interface Scope {
  all: boolean
  branch_ids: number[]
  room_ids: number[]
}

export interface User {
  id: number
  username: string
  full_name: string
  designation: string
  role: Role
  is_active: boolean
  totp_enabled: boolean
  /** An admin set this password; the user must pick a new one before using Orbit. */
  must_change_password: boolean
  permissions: Permission[]
  scope: Scope
  last_login_at: Ts | null
  created_at: Ts
}

export interface PermissionInfo {
  key: Permission
  label: string
  group: string
  phase: number
}

export interface OrbitEvent {
  id: number
  at: Ts
  severity: 'info' | 'warning' | 'critical'
  kind: string
  title: string
  device_id: number | null
  line_id: number | null
  firewall_id: number | null
  /** What happened since (the event itself is history): "approved" / "retired" on a "waiting for approval" event. */
  outcome?: string | null
}

export interface LineCounts {
  total: number
  up: number
  degraded: number
  down: number
}

export interface Overview {
  as_of: Ts
  systems: { total: number; online: number; offline: number }
  rdp_servers: {
    total: number
    online: number
    offline: number
    sessions_active: number
    sessions_idle: number
    sessions_disconnected: number
    /** RDP hosts by device type ({rdp_server: 12, shared_pc: 1, pc: 1}); the counts above cover all of them. */
    hosts_by_type?: Partial<Record<DeviceType, number>>
  }
  /** lan_only = where internet is expected (a warning); lan_only_expected = on trading-LAN-only devices (normal). */
  internet: { internet_ok: number; lan_only: number; offline: number; unknown: number; lan_only_expected?: number }
  lines: LineCounts & {
    /** Trading lines and internet lines (leased + broadband) apart. Missing in older payloads. */
    exchange?: LineCounts
    internet?: LineCounts
  }
  firewalls: { total: number; ok: number; warning: number; critical: number; unknown: number }
  /** PCs that asked to join themselves (agent, Orbit Setup, PC Helper). */
  pending_devices: number
  /** Pending PCs Orbit only saw through Remote Desktop sessions (no agent, nobody asked). */
  rdp_pending_devices?: number
  unknown_devices: number
  branches: { id: number; name: string; code: string; online: number; total: number }[]
  recent_events: OrbitEvent[]
}

export interface Room {
  id: number
  branch_id: number
  name: string
  code: string
  online: number
  total: number
  /** Really offline (the rest of total - online is unknown). */
  offline?: number
  /** PC placement: what the room is for (office | trading | server | other), and how many IP ranges it has. */
  kind?: 'office' | 'trading' | 'server' | 'other'
  ip_ranges?: number
}

export interface Branch {
  id: number
  name: string
  code: string
  is_head_office: boolean
  rooms: Room[]
  online: number
  total: number
  offline?: number
}

export interface DeviceSummary {
  id: number
  hostname: string
  serial: string | null
  type: DeviceType
  state: DeviceState
  online: OnlineState
  /** Online only through MeshCentral: the monitoring agent (Zabbix) is silent (request 117). */
  monitoring_missing?: boolean
  internet: InternetState
  health: Health
  branch_id: number | null
  room_id: number | null
  branch_name: string | null
  room_name: string | null
  primary_ip: string | null
  os_name: string | null
  /** windows | linux (the Linux agent's os.family, else the OS name); null / missing = not known yet. */
  os_family?: OsFamily | null
  logged_in_user: string | null
  uptime_seconds: number | null
  last_seen_at: Ts | null
  last_input_at: Ts | null
  rx_bps: number | null
  tx_bps: number | null
  sessions_count: number | null
  /** Logged-in user sessions now (agent item orbit.users); null = unknown / no agent data. */
  users_count?: number | null
  /** Scan-found devices only: printer | windows | camera | network_device | linux | web_device | unknown */
  guessed_kind?: string | null
  /** Scan-found devices only: the last scan that still listed it (a PC's network list keeps old entries for days).
   *  last_seen_at moves only when a PC confirmed it answered. */
  discovery_listed_at?: Ts | null
  /** How Orbit learned about the device. "rdp" = agentless PC seen only as an RDP client. */
  discovered_by?: DiscoveredBy
  /** server / rdp_server only: the branch whose PCs use it, and the default room for its new clients. */
  serves_branch_id?: number | null
  serves_branch_name?: string | null
  serves_room_id?: number | null
  serves_room_name?: string | null
  /** RDP clients: uses servers of two or more branches. */
  rdp_multi_branch?: boolean
  /** Why the placement rule left an RDP client where it is (e.g. "Connects to S1 (serves Branch 1) — choose a room"). */
  placement_note?: string | null
  /** Pending agent PCs whose first report is 15+ minutes late: how long they have waited, in minutes. */
  first_report_wait_minutes?: number | null
  /** ...and the approved device with the same name when the row looks like its leftover (an old Zabbix host). */
  leftover_of_id?: number | null
  leftover_of_name?: string | null
  /** Pending agent PCs that replaced an RDP-connected PC record: that record's room (Pending pre-selects it). */
  suggested_room_id?: number | null
  /** False when all the device's IPs are in trading networks: "LAN only" is then normal (neutral). */
  internet_expected?: boolean
  /** Agent devices: Orbit's type guess and why ("Rack chassis, 3 RDP users"). */
  type_guess?: DeviceType | null
  type_guess_reason?: string | null
  // Optional device-list columns. null = not reported, or not collected for this kind of device
  // (antivirus / windows_activation: Windows devices with the Orbit agent only).
  manufacturer?: string | null
  model?: string | null
  cpu?: string | null
  ram_gb?: number | null
  /** Sum of the fixed disks. */
  storage_total_gb?: number | null
  storage_free_gb?: number | null
  specs?: PcSpecs | null
  antivirus?: AntivirusBrief | null
  windows_activation?: WindowsActivation | null
  /** Connected monitors: the EDID count, else the most screens any session reports; null = not known (older backends: missing). */
  monitors_count?: number | null
  /** The Orbit agent version ("0.3.2"); null = no Orbit agent reported one (older backends: missing on the list). */
  agent_version?: string | null
  /** Data used (all traffic of the network cards, agent counters, IST days); null = no data. See lib/data-usage.ts. */
  data_today?: DataTotals | null
  data_7d?: DataTotals | null
  data_30d?: DataTotals | null
  /** First IST day with data in the last 30 days ("2026-09-28"); later than a period's start = history shorter than it. */
  data_first_day?: string | null
  // Phase 2b (lib/setup.ts): details from Orbit Setup or the dashboard. alias = a friendly name shown with the Windows
  // name; hostname stays the Windows name.
  alias?: string | null
  /** Who normally uses this PC. */
  assigned_user?: string | null
  /** The user to show next to the PC name in every table (request 103): the person set in the PC's details, else the
   * signed-in Windows user, else null / missing. Render with components/pc-name.tsx. */
  user_name?: string | null
  department?: string | null
  asset_tag?: string | null
  /** The PC's user agreed once, at install; null = no consent recorded. */
  consent?: DeviceConsent | null
  /** Pending list only: when the PC asked to join (its newest Orbit Setup enrollment, else when Orbit first saw it). */
  requested_at?: string | null
  /** The device's category (lib/categories.ts); null = none. On Pending: what Orbit Setup asked for. */
  category?: DeviceCategoryRef | null
  /** Pending list only (lib/access-history.ts): the newest request's install code NAME (never the code; null = none),
   *  and the agent / Orbit Setup versions that sent it (the agent's falls back to the version reported now). */
  request_code?: string | null
  request_agent_version?: string | null
  request_setup_version?: string | null
  /** Pending list only (T6): what the PC sent in Orbit Setup or "Change details"; null = nothing of its own. */
  setup_request?: PendingRequest | null
}

/** What a waiting PC sent ("setup": Orbit Setup, "pc": the tray's "Change details") or IT chose since ("admin"). Its
 *  name, user, department, asset tag, category and consent are the device's own fields. */
export interface PendingRequest {
  source: 'setup' | 'pc' | 'admin'
  sent_at: Ts
  /** The Windows name it sent. */
  hostname: string | null
  notes: string | null
  branch_id: number | null
  branch_name: string | null
  room_id: number | null
  room_name: string | null
}

/** The short form of a category on a device row. */
export interface DeviceCategoryRef {
  id: number
  name: string
  color: string
  market_hours_guard: boolean
}

export type OsFamily = 'windows' | 'linux'

/** Linux agent: package updates waiting (security ones apart when the distribution can tell). */
export interface LinuxUpdates {
  pending_count: number | null
  security_count: number | null
  reboot_required: boolean | null
  last_upgrade_at: Ts | null
  /** apt | dnf | yum | zypper | pacman */
  manager: string | null
}
/** Linux agent: the firewall (ufw, firewalld, nftables, iptables). */
export interface LinuxFirewall {
  enabled: boolean | null
  tool: string | null
}
/** Linux agent: LUKS disk encryption; root = the root file system. */
export interface Luks {
  root: 'on' | 'off' | 'unknown'
  volumes: { device: string | null; mount: string | null; encrypted: boolean | null }[]
}

/** Consent from Orbit Setup: when, the name the PC's user typed, the consent text version. */
export interface DeviceConsent {
  at: Ts
  by: string | null
  version: string | null
}

/** What Orbit Setup ("setup") or the PC's "Change details" ("pc") last sent; the room it asked for ("admin": IT chose
 *  that room on the Pending page). */
export interface DeviceEnrollment {
  source: 'setup' | 'pc' | 'admin'
  created_at: Ts
  updated_at: Ts
  branch_name: string | null
  room_name: string | null
}

/** Bytes received (download) and sent (upload) in a period. */
export interface DataTotals {
  rx_bytes: number
  tx_bytes: number
}

/** ok / outdated / off; none = the agent found no antivirus product; not_reported = no security report yet. */
export type AntivirusState = 'ok' | 'outdated' | 'off' | 'none' | 'not_reported'
export interface AntivirusBrief {
  state: AntivirusState
  name: string | null
  /** may_block = another product than Windows Defender is on (older backends: missing). */
  risk?: 'none' | 'may_block'
}

/** The Devices list's "PC specs" column: a short line, and the full details for the hover. */
export interface PcSpecs {
  line: string
  details: string[]
}

export type ActivationStatus = 'licensed' | 'unlicensed' | 'grace' | 'notification' | 'unknown'
/** GET /devices?activation= */
export type ActivationFilter = 'licensed' | 'not_licensed' | 'unknown'
export interface WindowsActivation {
  status: ActivationStatus
  /** Retail | OEM | Volume KMS | Volume MAK | Volume KMS host | Evaluation | other */
  channel: string | null
}
/** Device page: the list's fields plus the details. */
export interface WindowsActivationDetail extends WindowsActivation {
  status_code: number | null
  product: string | null
  /** Last 5 characters of the product key only. */
  partial_key: string | null
}

export interface ServesRuleMove {
  id: number
  hostname: string
  from_label: string | null
  to_room_id: number
  to_label: string
  rule: 'naming' | 'server' | 'general'
  multi_branch: boolean
}

export interface ServesRuleResult {
  moves: ServesRuleMove[]
  stay_pending: { id: number; hostname: string; reason: string; multi_branch: boolean }[]
  applied: boolean
}

// ---- Locations (bulk moves, naming rule, CSV layout) ----
export interface Skipped {
  id: number
  reason: string
}

export interface BulkUpdateResult {
  updated: number
  skipped: Skipped[]
}

export interface PlaceMove {
  id: number
  hostname: string
  from_room_id: number | null
  from_label: string | null
  to_room_id: number
  to_label: string
}

export interface PlaceByNameResult {
  moves: PlaceMove[]
  unmatched: { id: number; hostname: string; reason: string }[]
  already_placed: number
  applied: boolean
}

export type ImportAction = 'move' | 'update' | 'no_change' | 'error'

export interface ImportRow {
  line: number
  hostname: string
  device_id: number | null
  action: ImportAction
  from: string | null
  to: string | null
  type_change: { from: DeviceType; to: DeviceType } | null
  notes_change: boolean
  error: string | null
}

export interface ImportLayoutResult {
  rows: ImportRow[]
  applied: boolean
}

export interface Process {
  name: string
  title: string | null
  cpu_pct: number | null
  mem_mb: number | null
}

export interface RdpSession {
  id: number
  server_id: number
  server_name: string
  session_id: number
  username: string
  state: SessionState
  client_name: string | null
  /** Where the server's logons came from when that is safe to tell, else what the client reported. */
  client_ip: string | null
  /** The address the client reported itself, only when it differs from client_ip. */
  client_ip_reported?: string | null
  client_device_id: number | null
  /** The person at the client PC (request 103); null when none is known. */
  client_user_name?: string | null
  client_branch_name: string | null
  client_room_name: string | null
  logon_at: Ts
  /** PC Helper times; null/absent when the agent does not send them. */
  connect_at?: Ts | null
  disconnect_at?: Ts | null
  last_input_at?: Ts | null
  idle_seconds: number | null
  ended_at: Ts | null
  processes: Process[]
}

export type LogonEventKind = 'logon' | 'logoff' | 'failed' | 'lock' | 'unlock'

/** The client PC of the Remote Desktop session a logon event happened in (null fields when unclear). */
export interface LogonSessionClient {
  client_name: string | null
  client_ip: string | null
  client_device_id: number | null
}

export interface LogonEvent {
  id: number
  at: Ts
  event: LogonEventKind
  username: string
  domain: string | null
  logon_type: number | null
  logon_type_label: string | null
  source_ip: string | null
  /** The other machine the logon came from (never the device itself). */
  source_host: string | null
  /** That machine's device, when Orbit knows it. */
  source_device_id?: number | null
  /** A Remote Desktop logon that only reconnected to an existing session. */
  reconnect?: boolean
  /** Reconnects less than 60 s apart are one row (the last): how many, and when the first was. */
  repeat_count?: number
  first_at?: Ts | null
  /** A logon that ended at once while the user already worked there: a password prompt, not a sign-in. */
  password_check?: boolean
  /** A failed logon on the lock screen of this user's Remote Desktop session: the session's client PC. */
  in_rdp_session?: LogonSessionClient | null
  device_id: number
  hostname: string
  /** The person at the PC (request 103); `username` is who logged on. Older backends: missing. */
  user_name?: string | null
  branch_name: string | null
  room_name: string | null
}

/**
 * Can a remote session to this device start now? linked: its own Orbit agent reported its MeshCentral id; node_seen:
 * MeshCentral lists it; online: its MeshCentral agent is connected (null while not seen); reason: why not, or null.
 */
export interface MeshLink {
  linked: boolean
  node_seen: boolean
  online: boolean | null
  reason: string | null
  /** O78: Orbit started a few minutes ago and is still reading MeshCentral's list (online stays false). */
  checking?: boolean
}

/** Antivirus versus PC Helper (T11, the agent's orbit.antivirus item; backend app/orbit_av.py). */
export type OrbitAvState = 'yes' | 'no' | 'blocked' | 'off' | 'no_defender' | 'unknown' | 'unsafe'
export interface OrbitAv {
  exclusion: {
    state: OrbitAvState
    /** tamper_protection | policy | not_admin | hidden | skipped | not_tried | removed | users_can_write | ... */
    reason: string | null
    paths: string[]
    missing: string[]
    /** Excluded but no longer safe (a normal user owns it or can write into it); older backends: missing. */
    unsafe?: string[]
    choice: 'on' | 'off' | null
    set_at: Ts | null
  }
  defender: { present: boolean; mode: string | null; real_time: boolean | null; tamper_protected: boolean | null } | null
  other_av: { name: string; enabled: boolean; up_to_date: boolean }[]
  /** Defender events 1116 / 1117 of the last 30 days that name an Orbit file, newest first. */
  detections: { at: Ts | null; event_id: number; threat: string | null; action: string | null; path: string | null }[]
  exclusion_changes: { at: Ts | null; change: 'added' | 'removed'; path: string }[]
  events: string | null
  collected_at: Ts | null
}

/** Remote control's link to MeshCentral (backend app/remote_link.py; lib/remote-link.ts). */
export type RemoteLinkState = 'ok' | 'offline' | 'unknown_node' | 'no_mesh_agent' | 'other_server' | 'blocked' | 'not_reported'
/** Is an antivirus the cause? yes: a Defender detection; likely: the program file is gone; unknown: Orbit can't tell
 *  (no report, Defender's log unreadable, another antivirus active): RemoteLink.antivirus_note says which. */
export type AntivirusCause = 'yes' | 'likely' | 'no' | 'unknown'
export type MeshRepairStatus = 'requested' | 'sent' | 'done' | 'failed' | 'refused' | 'expired'

/** What the PC's Orbit agent (T7 agents) reports about its MeshCentral agent. */
export interface MeshAgentReport {
  service: string
  start_type: string | null
  exe: boolean
  /** Its settings file (.msh) was read. */
  msh?: boolean
  server_host: string | null
  server_port: number | null
  server_ours: boolean | null
  group_ours: boolean | null
  checked_host: string | null
  checked_port: number | null
  reachable: boolean | null
  defender_threat: string | null
  defender_at: string | null
  defender_action: string | null
  /** Installed without MeshCentral on purpose (-SkipMesh). */
  skipped?: boolean
  checked_at: string | null
}

/** The last "Repair remote control" of a device. */
export interface MeshRepair {
  status: MeshRepairStatus
  requested_at: Ts
  requested_by: string
  sent_at: Ts | null
  finished_at: Ts | null
  detail: string | null
  /** The admin chose "Replace anyway" (no readable .msh on the PC). */
  replace_unknown?: boolean
  /** A Trading PC in market hours: the PC gets the repair after this close time ("15:30"). */
  waits_for_close?: string | null
}

export interface RemoteLink {
  state: RemoteLinkState
  reason: string | null
  fix: string | null
  antivirus: AntivirusCause
  /** The antivirus answer in plain words ("Can't tell: Quick Heal is the active antivirus, ..."). */
  antivirus_note?: string | null
  /** Remote control should work on this device but doesn't. */
  broken: boolean
  /** false: remote control never serves this device (switches, printers, no Orbit agent). */
  applies: boolean
  report: MeshAgentReport | null
  can_repair: boolean
  repair_blocker: string | null
  /** No readable .msh: Orbit can't tell whose MeshCentral agent it is; only "Replace anyway" remains. */
  can_replace_unknown?: boolean
  repair: MeshRepair | null
  /** O78: Orbit started a few minutes ago and is still reading MeshCentral's list ("checking remote control…"). */
  checking?: boolean
}

export interface DeviceDetail extends DeviceSummary {
  windows_activation?: WindowsActivationDetail | null
  hardware: {
    manufacturer: string | null
    model: string | null
    cpu: string | null
    cpu_cores: number | null
    ram_gb: number | null
    disks: { name: string; size_gb: number; free_gb: number; media: string | null }[]
    bios_serial: string | null
    /** rack | server | desktop | laptop | vm | other | unknown; "" from an older agent */
    chassis?: string | null
    // Agent 0.2.4 (lib/pc-data.ts). null / missing = not reported yet (older agent).
    monitors?: Monitor[] | null
    peripherals?: { keyboards: { name: string }[]; mice: { name: string }[] } | null
    printers?: Printer[] | null
    network_link?: NetworkLink | null
  }
  os: {
    name: string | null
    version: string | null
    build: string | null
    install_date: Ts | null
    last_boot_at: Ts | null
    /** Linux devices: "linux", the kernel and the desktop environment ("GNOME"; null = none). */
    family?: OsFamily | null
    kernel?: string | null
    desktop?: string | null
  }
  ips: { interface: string; ip: string; prefix: number; mac: string | null; gateway: string | null; dhcp: boolean }[]
  open_ports: { proto: 'tcp' | 'udp'; port: number; address: string; process: string | null }[]
  software: { name: string; version: string | null; publisher: string | null; installed_on: Ts | null }[]
  security: {
    antivirus: { name: string; enabled: boolean; up_to_date: boolean } | null
    windows_update: { pending_count: number; last_installed_at: Ts | null } | null
    // Agent 0.2.4 (lib/pc-data.ts). null / missing = not reported yet; local_admins null with the others present =
    // the agent could not read the group.
    bitlocker?: Bitlocker | null
    local_admins?: LocalAdmin[] | null
    screen_lock?: ScreenLock | null
    firewall?: WindowsFirewall | null
    // Linux agent (lib/linux.ts). null / missing = not reported. local_admins holds the sudo / wheel members there.
    linux_updates?: LinuxUpdates | null
    linux_firewall?: LinuxFirewall | null
    luks?: Luks | null
    // T11 (lib/orbit-av.ts): Orbit on Windows Security's allowed list, other antivirus, detections. null = not reported.
    orbit_av?: OrbitAv | null
  }
  risky_ports: RiskyPort[]
  /** Installed programs that match a risky-software rule (older backends: missing). */
  risky_software?: RiskySoftware[]
  security_issues: SecurityIssue[]
  sessions: RdpSession[]
  /** Latest ended RDP sessions this PC opened (empty for rdp_server). */
  session_history?: RdpSession[]
  /** An RDP host: RDP server, shared PC, or a PC / server that hosts sessions from other machines now. */
  session_host?: boolean
  /** Everyone logged in on this machine now, busiest CPU first. */
  users?: DeviceUser[]
  /** null = no fresh orbit.users data (no agent, offline, older agent). */
  users_totals?: UsersTotals | null
  last_logons: LogonEvent[]
  remote: {
    mesh_node_id: string | null
    rdp_address: string | null
    /** Remote control through MeshCentral (lib/remote.ts). Missing from older backends. */
    mesh?: MeshLink
  }
  /** Why remote control works or not, and its repair (lib/remote-link.ts). Missing from older backends. */
  remote_link?: RemoteLink | null
  zabbix_host_id: string | null
  agent_version: string | null
  notes: string | null
  /** type=switch with port data, else null */
  switch?: SwitchInfo | null
  /** The managed switch port this device's MAC is on */
  connected_switch_port?: SwitchPortRef | null
  /** Seen only because this server serves one of the user's branches: read-only. */
  view_only?: boolean
  /** Retired devices: when, and the device that replaced it (an RDP-connected PC record whose PC got the agent). */
  retired_at?: Ts | null
  replaced_by?: { id: number; hostname: string; discovered_by: DiscoveredBy } | null
  /** Open identity alerts: another agent says it is this device (security review D1). Empty = nothing to decide. */
  identity_claims?: IdentityClaim[]
  /** Request 139: the antivirus on this PC and what it may do to PC Helper; null = none reported. */
  av_risk?: import('./antivirus').AvRisk | null
  /** Phase 2b: what Orbit Setup (or the PC's "Change details") last sent; null = none. */
  enrollment?: DeviceEnrollment | null
  /** Can Orbit wake it again after a Sleep (lib/wake.ts); null / missing = not a PC or server with the agent. */
  wake?: WakeReadiness | null
  /** Request 142: Orbit Doctor's last report (PC Helper 0.7.3+); null / missing = not reported. */
  orbit_doctor?: OrbitDoctor | null
}

/** What Orbit Doctor (PC Helper 0.7.3+, item orbit.doctor; backend app/orbit_doctor.py) checked and repaired. */
export interface OrbitDoctor {
  /** false = Orbit Doctor has not run yet on the PC. */
  doctor: boolean
  version: string | null
  last_run_at: Ts | null
  last_result: string | null
  /** check name → its last status (ok | repaired | failed | reported | skipped ...). */
  checks: Record<string, string>
  /** Checks waiting after a repair that did not work: 15 min, 1 h, 4 h, then 24 h. */
  backoff: { check: string; fails: number; next_at: Ts | null; detail: string | null }[]
  /** Newest first. */
  repairs: { at: Ts | null; check: string; ok: boolean; detail: string | null }[]
  /** What it only reported (e.g. a service a person disabled), newest first. */
  reported: { at: Ts | null; check: string; detail: string | null }[]
  remote_stuck: boolean
  /** PC Helper 0.7.8 (O139): Windows (WMI) reads that did not answer in time, newest first; absent before 0.6.25. */
  wmi_hangs?: { at: Ts | null; collector: string | null; query: string; seconds: number | null; kind: 'hung' | 'timeout' }[]
  wmi_hangs_24h?: number
  /** PC Helper 0.7.9 (request 171): frozen-monitor restarts in 24 hours, and the PC clock against the Orbit server. */
  monitor_hung_24h?: number
  monitor_hung_last_at?: Ts | null
  /** Seconds; + = the PC clock is behind. */
  clock_skew_seconds?: number | null
  clock_fixed_at?: Ts | null
  checked_at: Ts | null
  error: string | null
}

// ---- Agent 0.2.4 hardware and security fields (docs/api-contract.md "New agent data") ----
export interface Monitor {
  manufacturer: string | null
  model: string | null
  serial: string | null
  year: number | null
}
export interface Printer {
  name: string
  driver: string | null
  port: string | null
  network: boolean
  default: boolean
  shared: boolean
}
export interface NetworkLink {
  kind: 'ethernet' | 'wifi' | 'both' | 'none'
  wifi: { ssid: string | null; signal_pct: number | null; band: string | null; rx_mbps: number | null; tx_mbps: number | null } | null
}
export type Protection = 'on' | 'off' | 'unknown'
export interface Bitlocker {
  volumes: { drive: string; protection: Protection; status: string | null; method: string | null }[]
  system_drive: Protection
  /** Why nothing was read: not_installed (no BitLocker on this Windows: off), access_denied, error. */
  reason?: 'not_installed' | 'access_denied' | 'error' | null
}
export interface LocalAdmin {
  name: string
  kind: 'user' | 'group'
  /** unknown = a deleted or orphaned account (listed by its SID). */
  source: 'local' | 'domain' | 'azure' | 'unknown'
}
export interface ScreenLock {
  enabled: boolean | null
  timeout_seconds: number | null
  source: 'policy' | 'user' | 'none' | 'unknown'
  users_checked?: number | null
  users_without_lock?: number | null
}
export interface WindowsFirewall {
  domain: boolean | null
  private: boolean | null
  public: boolean | null
  /** The profiles in use now. */
  active?: ('domain' | 'private' | 'public')[]
}

/**
 * zabbix_host: a second Zabbix host reports this device's key (critical). mesh_node: a different MeshCentral node id
 * was reported (warning). os_family: the device reports another OS (Windows / Linux) and nothing confirms it
 * (critical; its current rules stay on). Nothing from the claim is used until an admin decides
 * (POST /devices/{id}/identity).
 */
export interface IdentityClaim {
  id: number
  kind: 'zabbix_host' | 'mesh_node' | 'os_family'
  severity: 'critical' | 'warning'
  host_id: string | null
  host_name: string | null
  bound_host_id: string | null
  bound_host_name: string | null
  ips: string[]
  agent_version: string | null
  mesh_node_id: string | null
  current_mesh_node_id: string | null
  first_seen_at: Ts
  last_seen_at: Ts | null
  /** os_family: the OS the device reports, and the one Orbit keeps now. */
  os_family?: 'windows' | 'linux' | null
  current_os_family?: 'windows' | 'linux' | null
  /** Request 122: a second PC reports through this device's own Zabbix host with other hardware ("split" applies). */
  second_pc?: boolean
}

export type IdentityAction = 'keep' | 'move' | 'accept_mesh' | 'accept_os' | 'split'

/** GET /auth/step-up: whether this browser confirmed "it's you" in the last 5 minutes. */
export interface StepUpState {
  active: boolean
  expires_at: Ts | null
  methods: ('password' | 'totp')[]
  /** How long a new confirmation lasts (Settings > Sign-in). */
  minutes?: number
}

export interface SwitchPort {
  index: number
  name: string
  alias: string
  admin_up: boolean
  oper_up: boolean
  speed_mbps: number | null
  rx_bps: number | null
  tx_bps: number | null
  /** errors per second */
  errors_in: number | null
  errors_out: number | null
  macs: string[]
  uplink: boolean
  neighbor: string | null
  connected_device: { id: number; hostname: string } | null
}

export interface SwitchInfo {
  model: string | null
  uptime_seconds: number | null
  ports: SwitchPort[]
}

export interface SwitchPortRef {
  switch_id: number
  switch_name: string
  port_name: string
}

export interface SwitchSnmp {
  version: '2c' | '3'
  community?: string
  security_name?: string
  auth_protocol?: 'md5' | 'sha1' | 'sha224' | 'sha256' | 'sha384' | 'sha512'
  auth_passphrase?: string
  /** aes256c = AES-256 with the Cisco key extension (FortiOS "aes256cisco"). */
  priv_protocol?: 'des' | 'aes128' | 'aes192' | 'aes256' | 'aes256c'
  priv_passphrase?: string
  vendor_template?: string
}

export type MetricKey = 'cpu' | 'ram' | 'rx' | 'tx' | 'latency' | 'loss'
export type MetricRange = '1h' | '24h' | '7d'
export interface MetricSeries {
  metric: string
  unit: string
  points: [Ts, number][]
}

export interface RdpServer extends DeviceSummary {
  sessions_active: number
  sessions_idle: number
  sessions_disconnected: number
  cpu_pct: number | null
  ram_pct: number | null
  /** Each user's slice of the server's CPU and RAM, busiest CPU first. Empty without fresh data. */
  user_loads?: UserLoad[]
  mem_total_mb?: number | null
}

// ---- Logged-in users and their resources (agent item orbit.users) ----
export interface UserApp {
  name: string
  count: number
  cpu_pct: number | null
  mem_mb: number | null
}

export interface DeviceUser {
  session_id: number
  username: string
  domain: string | null
  state: SessionState
  logon_at: Ts | null
  connect_at?: Ts | null
  disconnect_at?: Ts | null
  last_input_at?: Ts | null
  idle_seconds: number | null
  /** The screen is locked since then (Windows lock / unlock events); null = not locked, or not known. */
  locked_at?: Ts | null
  client_name: string | null
  client_ip: string | null
  client_device_id: number | null
  client_branch_name: string | null
  client_room_name: string | null
  /** Share of the whole machine (all cores), average over the last ~60 s. */
  cpu_pct: number | null
  mem_mb: number | null
  /** Share of the machine's RAM. */
  mem_pct: number | null
  process_count: number | null
  /** Bytes per second from the process I/O counters (file, disk and device I/O). */
  disk_read_bps: number | null
  disk_write_bps: number | null
  gpu_pct: number | null
  /** Established TCP connections of the user's programs: a network-activity hint, not bytes. */
  connections: number | null
  top_apps: UserApp[]
  /** Agent 0.3.0: the session helper's agent version (null: older helper, none, or older agent; older backends: missing). */
  helper_version?: string | null
  /** Set when the session's helper is older than the device's agent, or missing (shown under the user name). */
  helper_note?: string | null
  /** This session's screens (a Remote Desktop session with several monitors too); null = not reported (older agent / helper). */
  screens?: Screen[] | null
  /** The WTS station: "Console" (the machine's own screen), "RDP-Tcp#N" (Remote Desktop); null / missing = not reported or none. */
  station?: string | null
}

/** One screen of a session: resolution in pixels. */
export interface Screen {
  w: number
  h: number
  primary: boolean
}

export interface UsersTotals {
  cpu_count: number | null
  mem_total_mb: number | null
  gpu_available: boolean | null
  collected_at: Ts | null
  /** Seconds the CPU / disk / GPU values are averaged over (about 60; a few seconds for a short sample). */
  cpu_window_s?: number | null
}

export interface UserLoad {
  session_id: number
  username: string
  state: SessionState
  cpu_pct: number | null
  mem_mb: number | null
  mem_pct: number | null
}

export interface Line {
  id: number
  name: string
  kind: LineKind
  isp: string
  circuit_id: string | null
  speed_mbps: number | null
  branch_id: number | null
  branch_name: string | null
  gateway_ip: string | null
  static_ips: string[]
  firewall_id: number | null
  firewall_port: string | null
  support_phone: string | null
  state: LineState
  latency_ms: number | null
  loss_pct: number | null
  rx_bps: number | null
  tx_bps: number | null
  inside_ok: boolean | null
  outside_ok: boolean | null
  static_ip_checks: { ip: string; outside_ok: boolean | null; latency_ms: number | null }[]
  uptime_pct_30d: number | null
  last_change_at: Ts | null
  // Trading lines only (kind "exchange"); null / [] for internet lines. Optional so older payloads still type-check.
  /** Trading member / broker network, e.g. "Share India". */
  member?: string | null
  /** Exchange segments the line carries, e.g. ["NSE", "BSE", "MCX"]. */
  segments?: Segment[]
  /** Who pings the probe IPs: a PC on the trading network (agent) or the Orbit server. */
  check_method?: CheckMethod | null
  check_device_id?: number | null
  check_device_name?: string | null
  probe_ips?: string[]
  /** Effective "degraded" latency limit (default 50 ms). */
  latency_threshold_ms?: number | null
  /** Effective market hours (union of the segments' sessions when the line has none of its own). */
  market_hours?: MarketHours | null
  market_hours_custom?: boolean
  market_open?: boolean | null
  /** Effective group (default: the member). */
  pair_group?: string | null
  pair_role?: PairRole | null
  probe_checks?: ProbeCheck[]
  market_uptime_today_pct?: number | null
  market_uptime_30d_pct?: number | null
}

export type Segment = 'NSE' | 'BSE' | 'MCX' | 'NCDEX'
export type CheckMethod = 'agent' | 'server'
export type PairRole = 'primary' | 'backup'
export type PairState = 'ok' | 'degraded' | 'backup' | 'lost' | 'unknown'

/** Trading session in IST. days: 0 = Monday … 6 = Sunday. */
export interface MarketHours {
  start: string
  end: string
  days: number[]
  /** The close while US daylight saving is off (MCX: "23:55", early November to mid March); absent = `end` all year. */
  winter_end?: string | null
}

export interface ProbeCheck {
  ip: string
  /** null = no data yet */
  ok: boolean | null
  latency_ms: number | null
  max_ms: number | null
  loss_pct: number | null
  source: 'server' | 'agent' | 'demo' | null
}

/** A redundant group of trading lines, e.g. Share India over Tata (primary) and Airtel (backup); may be one line. */
export interface LinePair {
  group: string
  member: string | null
  segments: Segment[]
  label: string
  state: PairState
  title: string
  line_ids: number[]
  market_open: boolean
}

export interface LineList {
  items: Line[]
  /** Missing in older payloads. */
  pairs?: LinePair[]
  as_of: Ts
}

/** Body of POST /lines and PATCH /lines/{id} (docs/api-contract.md). */
export interface LineInput {
  name: string
  kind: LineKind
  isp: string
  circuit_id: string | null
  speed_mbps: number | null
  branch_id: number | null
  gateway_ip: string | null
  static_ips: string[]
  firewall_id: number | null
  firewall_port: string | null
  support_phone: string | null
  member?: string | null
  segments?: Segment[]
  probe_ips?: string[]
  latency_threshold_ms?: number | null
  market_hours?: MarketHours | null
  pair_group?: string | null
  pair_role?: PairRole | null
  check_method?: CheckMethod | null
  check_device_id?: number | null
}

export interface Firewall {
  id: number
  name: string
  brand: FirewallBrand
  model: string | null
  mgmt_ip: string
  branch_id: number | null
  branch_name: string | null
  firmware: string | null
  health: Health
  online: OnlineState
  cpu_pct: number | null
  mem_pct: number | null
  sessions: number | null
  uptime_seconds: number | null
  wan: { name: string; line_id: number | null; state: LineState; rx_bps: number | null; tx_bps: number | null }[]
  vpn_tunnels: { name: string; up: boolean }[]
  threats_24h: number | null
  api_connected: boolean
  snmp_connected: boolean
  /** Only whether SNMP settings / an API login are saved; the values are never returned. */
  snmp_saved: boolean
  api_saved: boolean
  /** Why SNMP / the API isn't connected: one plain line each with what to ask the firewall team for. */
  snmp_error?: string | null
  api_error?: string | null
}

/** What the syslog and SNMP trap receivers took in and dropped (security review C6); null = no counters. */
export interface LogIntake {
  window_hours: number
  syslog: { received: number; over_limit: number; dropped: number; last_sample_at: string | null } | null
  traps: { received: number; passed: number; too_large: number; over_limit: number; log_full: number } | null
}

/** Body of POST /firewalls and PATCH /firewalls/{id}. Secrets are write-only. */
export interface FirewallInput {
  name?: string
  brand?: FirewallBrand
  model?: string | null
  mgmt_ip?: string
  branch_id?: number | null
  snmp?: Partial<SwitchSnmp> | null
  api_token?: string | null
  api_username?: string | null
  api_port?: number | null
  api_cert_sha256?: string | null
}

export interface FirewallTestResult {
  snmp_ok: boolean
  api_ok: boolean
  message: string
  firmware: string | null
  model: string | null
  /** The SNMP and API parts of `message` (null in demo mode, where `message` says so). */
  snmp_message?: string | null
  api_message?: string | null
}

export interface Network {
  id: number
  cidr: string
  name: string | null
  source: 'firewall' | 'manual' | 'agent'
  firewall_id: number | null
  branch_id: number | null
  room_id: number | null
  gateway: string | null
  vlan: number | null
  purpose: NetworkPurpose
  devices_total: number
  devices_online: number
  /** Online devices here that report "LAN only" (a hint that this may be a trading LAN). */
  devices_lan_only?: number
}

/** Body of POST /networks and PATCH /networks/{id} (PATCH sends only the changed fields). */
export interface NetworkInput {
  cidr?: string
  name?: string | null
  purpose?: NetworkPurpose
  branch_id?: number | null
  gateway?: string | null
  vlan?: number | null
}

/** GET /devices/ignored: a scan-found device an admin ignored on the Pending page. */
export interface IgnoredDevice {
  id: number
  hostname: string
  primary_ip: string | null
  guessed_kind: string | null
  ignored_at: Ts | null
  ignored_by: string | null
  last_seen_at: Ts | null
}

/** Security page "not reported" lists: GET /devices?not_reported=antivirus|updates. */
export type NotReported = 'antivirus' | 'updates'

/** GET /networks: where networks of each purpose are used. */
export interface PurposeUsage {
  purpose: NetworkPurpose
  networks: number
  devices: number
  devices_online: number
}

export interface AuditEntry {
  id: number
  at: Ts
  user_id: number | null
  username: string | null
  action: string
  target_type: string | null
  target_id: number | string | null
  /** The target's name now: a username, a device's host name, or the devices of a bulk approval. */
  target_name?: string | null
  detail: Record<string, unknown>
  ip: string | null
}

export type RiskSeverity = 'critical' | 'warning' | 'info'
export type SecurityIssueKind =
  | 'antivirus_off'
  | 'antivirus_outdated'
  | 'updates_pending'
  | 'windows_not_activated'
  | 'risky_port'
  | 'risky_software'
  | 'disk_low'
  // Security status from agent 0.2.4
  | 'disk_not_encrypted'
  | 'screen_lock_off'
  | 'firewall_off'
  | 'too_many_admins'
  // Phase 3: an enforced restriction found changed on the PC
  | 'restriction_drift'

export interface RiskyPort {
  proto: 'tcp' | 'udp'
  port: number
  address: string
  process: string
  name: string
  severity: RiskSeverity
  reason: string
  fix: string
}

/** An installed program that matches a risky-software rule (remote-control tool, torrent program, game). */
export interface RiskySoftware {
  /** As installed, e.g. "UltraViewer 6.6". */
  name: string
  version: string
  /** The rule's name, e.g. "UltraViewer". */
  rule: string
  category: 'remote_control' | 'torrent' | 'game'
  severity: RiskSeverity
  reason: string
  fix: string
}

export interface SecurityIssue {
  kind: SecurityIssueKind
  severity: RiskSeverity
  title: string
  detail: string
  port: number | null
}

export interface FleetIssue extends SecurityIssue {
  device_id: number
  hostname: string
  /** The person at the PC (request 103); older backends: missing. */
  user_name?: string | null
  branch_name: string | null
  room_name: string | null
}

export interface SecurityFleet {
  as_of: Ts
  /** linux: Linux devices among `devices` (they count only where their rule applies; older backends: missing). */
  totals: { devices: number; with_issues: number; critical: number; warning: number; linux?: number }
  antivirus: { ok: number; off: number; outdated: number; unknown: number }
  updates: { up_to_date: number; pending: number; unknown: number }
  /** not_licensed = unlicensed, grace period or notification; unknown = not reported yet or the check failed. */
  activation?: { licensed: number; not_licensed: number; unknown: number }
  risky_ports: { port: number; proto: 'tcp' | 'udp'; name: string; severity: RiskSeverity; device_count: number }[]
  issues: FleetIssue[]
  /** Security status from agent 0.2.4 (older backends: missing). not_reported = the agent is older than 0.2.4. */
  encryption?: { encrypted: number; not_encrypted: number; unknown: number; not_reported: number }
  screen_lock?: { ok: number; off: number; long: number; unknown: number; not_reported: number; max_minutes: number }
  firewall?: { on: number; off: number; unknown: number; not_reported: number }
  local_admins?: { ok: number; too_many: number; unknown: number; not_reported: number; limit: number }
  /** Phase 3 restrictions: devices that get a policy, by overall state (older backends: missing). */
  restrictions?: {
    devices: number
    compliant: number
    drift: number
    error: number
    pending: number
    not_supported: number
    report_only: number
    off: number
    not_reported: number
    paused: number
    /** Stopped reporting after a drift (older backends: missing). */
    silent?: number
  } | null
}

export interface HealthInfo {
  status: string
  version: string
  data_source: 'demo' | 'zabbix'
  db: string
}

/** Where unknown devices come from: the PCs' own ARP tables (default), the VM's probe, Zabbix discovery rules. */
export type DiscoverySource = 'agents' | 'probe' | 'zabbix'

export interface DiscoveryRun {
  id: string
  trigger: 'schedule' | 'manual'
  started_at: Ts
  finished_at: Ts | null
  duration_seconds: number | null
  sources?: DiscoverySource[]
  targets: string[]
  hosts_probed: number
  /** Agents whose ARP tables were read. */
  agents?: number
  found: number
  new: number
  known: number
  retired: number
  /** A network answered implausibly (the VM's NAT): nothing was added or retired from it. */
  unreliable?: boolean
  unreliable_networks?: string[]
  errors: string[]
}

export interface DiscoveryStatus {
  enabled: boolean
  running: boolean
  interval_minutes: number
  sources: DiscoverySource[]
  next_run_at: Ts | null
  current_run: { id: string; trigger: 'schedule' | 'manual'; started_at: Ts } | null
  last_run: DiscoveryRun | null
}
