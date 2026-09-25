// Types mirror docs/api-contract.md exactly. Change the contract first, then this file.

export type DeviceType =
  | 'pc'
  | 'server'
  | 'rdp_server'
  | 'rdp_client'
  | 'firewall'
  | 'switch'
  | 'printer'
  | 'other'
  | 'unknown'
export type DeviceState = 'pending' | 'approved' | 'retired'
export type OnlineState = 'online' | 'offline' | 'unknown'
export type InternetState = 'internet_ok' | 'lan_only' | 'offline' | 'unknown'
export type Health = 'ok' | 'warning' | 'critical' | 'unknown'
export type SessionState = 'active' | 'idle' | 'disconnected'
export type LineKind = 'leased' | 'broadband'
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
  | 'remote.connect'
  | 'remote.screenshot'
  | 'power.control'
  | 'firewall.control'
  | 'audit.view'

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
  }
  internet: { internet_ok: number; lan_only: number; offline: number; unknown: number }
  lines: { total: number; up: number; degraded: number; down: number }
  firewalls: { total: number; ok: number; warning: number; critical: number; unknown: number }
  pending_devices: number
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
}

export interface Branch {
  id: number
  name: string
  code: string
  is_head_office: boolean
  rooms: Room[]
  online: number
  total: number
}

export interface DeviceSummary {
  id: number
  hostname: string
  serial: string | null
  type: DeviceType
  state: DeviceState
  online: OnlineState
  internet: InternetState
  health: Health
  branch_id: number | null
  room_id: number | null
  branch_name: string | null
  room_name: string | null
  primary_ip: string | null
  os_name: string | null
  logged_in_user: string | null
  uptime_seconds: number | null
  last_seen_at: Ts | null
  last_input_at: Ts | null
  rx_bps: number | null
  tx_bps: number | null
  sessions_count: number | null
  /** Scan-found devices only: printer | windows | camera | network_device | linux | web_device | unknown */
  guessed_kind?: string | null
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
  client_ip: string | null
  client_device_id: number | null
  client_branch_name: string | null
  client_room_name: string | null
  logon_at: Ts
  idle_seconds: number | null
  ended_at: Ts | null
  processes: Process[]
}

export type LogonEventKind = 'logon' | 'logoff' | 'failed' | 'lock' | 'unlock'

export interface LogonEvent {
  id: number
  at: Ts
  event: LogonEventKind
  username: string
  domain: string | null
  logon_type: number | null
  logon_type_label: string | null
  source_ip: string | null
  source_host: string | null
  device_id: number
  hostname: string
  branch_name: string | null
  room_name: string | null
}

export interface DeviceDetail extends DeviceSummary {
  hardware: {
    manufacturer: string | null
    model: string | null
    cpu: string | null
    cpu_cores: number | null
    ram_gb: number | null
    disks: { name: string; size_gb: number; free_gb: number; media: string | null }[]
    bios_serial: string | null
  }
  os: {
    name: string | null
    version: string | null
    build: string | null
    install_date: Ts | null
    last_boot_at: Ts | null
  }
  ips: { interface: string; ip: string; prefix: number; mac: string | null; gateway: string | null; dhcp: boolean }[]
  open_ports: { proto: 'tcp' | 'udp'; port: number; address: string; process: string | null }[]
  software: { name: string; version: string | null; publisher: string | null; installed_on: Ts | null }[]
  security: {
    antivirus: { name: string; enabled: boolean; up_to_date: boolean } | null
    windows_update: { pending_count: number; last_installed_at: Ts | null } | null
  }
  risky_ports: RiskyPort[]
  security_issues: SecurityIssue[]
  sessions: RdpSession[]
  last_logons: LogonEvent[]
  remote: { mesh_node_id: string | null; rdp_address: string | null }
  zabbix_host_id: string | null
  agent_version: string | null
  notes: string | null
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
  devices_total: number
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
  detail: Record<string, unknown>
  ip: string | null
}

export type RiskSeverity = 'critical' | 'warning' | 'info'
export type SecurityIssueKind = 'antivirus_off' | 'antivirus_outdated' | 'updates_pending' | 'risky_port' | 'disk_low'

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
  branch_name: string | null
  room_name: string | null
}

export interface SecurityFleet {
  as_of: Ts
  totals: { devices: number; with_issues: number; critical: number; warning: number }
  antivirus: { ok: number; off: number; outdated: number; unknown: number }
  updates: { up_to_date: number; pending: number; unknown: number }
  risky_ports: { port: number; proto: 'tcp' | 'udp'; name: string; severity: RiskSeverity; device_count: number }[]
  issues: FleetIssue[]
}

export interface HealthInfo {
  status: string
  version: string
  data_source: 'demo' | 'zabbix'
  db: string
}

export interface DiscoveryRun {
  id: string
  trigger: 'schedule' | 'manual'
  started_at: Ts
  finished_at: Ts | null
  duration_seconds: number | null
  targets: string[]
  hosts_probed: number
  found: number
  new: number
  known: number
  retired: number
  errors: string[]
}

export interface DiscoveryStatus {
  enabled: boolean
  running: boolean
  interval_minutes: number
  sources: ('probe' | 'zabbix')[]
  next_run_at: Ts | null
  current_run: { id: string; trigger: 'schedule' | 'manual'; started_at: Ts } | null
  last_run: DiscoveryRun | null
}
