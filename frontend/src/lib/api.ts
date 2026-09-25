import type {
  AuditEntry,
  Branch,
  BulkUpdateResult,
  DeviceDetail,
  DeviceSummary,
  DeviceType,
  DiscoveryStatus,
  Firewall,
  FirewallInput,
  FirewallTestResult,
  ImportLayoutResult,
  Line,
  LogonEvent,
  MetricKey,
  MetricRange,
  MetricSeries,
  Network,
  Overview,
  Paged,
  PermissionInfo,
  PlaceByNameResult,
  RdpServer,
  RdpSession,
  Room,
  SecurityFleet,
  ServesRuleResult,
  SwitchSnmp,
  User,
} from './types'

export class ApiError extends Error {
  status: number
  code: string | undefined
  constructor(status: number, message: string, code?: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

type Query = Record<string, string | number | boolean | null | undefined>

function qs(q?: Query): string {
  if (!q) return ''
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== null && v !== '') p.set(k, String(v))
  const s = p.toString()
  return s ? `?${s}` : ''
}

let onUnauthorized: (() => void) | null = null
export function setUnauthorizedHandler(fn: () => void) {
  onUnauthorized = fn
}

// Called when the server says the user still has a temporary password (403 password_change_required).
let onPasswordChangeRequired: (() => void) | null = null
export function setPasswordChangeHandler(fn: () => void) {
  onPasswordChangeRequired = fn
}

async function request<T>(method: string, path: string, body?: unknown, query?: Query): Promise<T> {
  const res = await fetch(`/api${path}${qs(query)}`, {
    method,
    credentials: 'same-origin',
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  if (res.status === 204) return undefined as T
  let data: unknown = null
  const text = await res.text()
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = { detail: text }
    }
  }
  if (!res.ok) {
    const d = (data ?? {}) as { detail?: unknown; code?: string }
    const msg = typeof d.detail === 'string' ? d.detail : `Request failed (${res.status})`
    const err = new ApiError(res.status, msg, d.code)
    if (res.status === 401 && path !== '/auth/login' && path !== '/auth/me') onUnauthorized?.()
    if (res.status === 403 && d.code === 'password_change_required') onPasswordChangeRequired?.()
    throw err
  }
  return data as T
}

const get = <T>(p: string, q?: Query) => request<T>('GET', p, undefined, q)
const post = <T>(p: string, b?: unknown) => request<T>('POST', p, b ?? {})
const patch = <T>(p: string, b: unknown) => request<T>('PATCH', p, b)
const del = <T>(p: string) => request<T>('DELETE', p)

export const api = {
  // auth
  login: (b: { username: string; password: string; totp_code?: string }) => post<{ user: User }>('/auth/login', b),
  logout: () => post<void>('/auth/logout'),
  me: () => get<User>('/auth/me'),
  changePassword: (b: { current_password: string; new_password: string }) => post<void>('/auth/change-password', b),
  totpSetup: () => post<{ secret: string; otpauth_uri: string }>('/auth/totp/setup'),
  totpEnable: (code: string) => post<void>('/auth/totp/enable', { code }),
  totpDisable: (password: string) => post<void>('/auth/totp/disable', { password }),

  // users
  users: () => get<Paged<User>>('/users'),
  createUser: (b: Partial<User> & { password: string }) => post<User>('/users', b),
  updateUser: (id: number, b: Partial<User>) => patch<User>(`/users/${id}`, b),
  resetPassword: (id: number, b: { new_password: string; admin_password: string }) =>
    post<void>(`/users/${id}/reset-password`, b),
  permissions: () => get<PermissionInfo[]>('/permissions'),

  // overview + hierarchy
  overview: () => get<Overview>('/overview'),
  tree: () => get<Branch[]>('/tree'),
  createBranch: (b: { name: string; code: string; is_head_office: boolean }) => post<Branch>('/branches', b),
  updateBranch: (id: number, b: Partial<{ name: string; code: string; is_head_office: boolean }>) =>
    patch<Branch>(`/branches/${id}`, b),
  /** With `withEmptyRooms`, the branch's rooms are deleted too (the server refuses if any room has devices). */
  deleteBranch: (id: number, withEmptyRooms = false) =>
    del<void>(`/branches/${id}${withEmptyRooms ? '?with_empty_rooms=true' : ''}`),
  createRoom: (b: { branch_id: number; name: string; code: string }) => post<Room>('/rooms', b),
  updateRoom: (id: number, b: Partial<{ name: string; code: string; branch_id: number }>) => patch<Room>(`/rooms/${id}`, b),
  deleteRoom: (id: number) => del<void>(`/rooms/${id}`),

  // locations
  bulkUpdateDevices: (b: { ids: number[]; room_id?: number; type?: DeviceType }) =>
    post<BulkUpdateResult>('/devices/bulk-update', b),
  placeByName: (b: { dry_run: boolean; ids?: number[] }) => post<PlaceByNameResult>('/devices/place-by-name', b),
  importLayout: (b: { csv: string; dry_run: boolean }) => post<ImportLayoutResult>('/devices/import-layout', b),
  exportLayoutUrl: '/api/devices/export-layout',

  // devices
  devices: (q?: Query) => get<Paged<DeviceSummary>>('/devices', q),
  device: (id: number) => get<DeviceDetail>(`/devices/${id}`),
  deviceMetrics: (id: number, metric: MetricKey, range: MetricRange) =>
    get<MetricSeries>(`/devices/${id}/metrics`, { metric, range }),
  pending: () => get<Paged<DeviceSummary>>('/devices/pending'),
  approve: (id: number, b: { room_id: number; type?: string }) => post<DeviceSummary>(`/devices/${id}/approve`, b),
  approveBulk: (b: { ids: number[]; room_id?: number; use_naming_rule: boolean }) =>
    post<{ approved: number; skipped: { id: number; reason: string }[] }>('/devices/approve-bulk', b),
  addDevice: (b: {
    hostname: string
    type: string
    ip: string
    room_id: number
    serial?: string
    notes?: string
    snmp?: SwitchSnmp
  }) =>
    post<DeviceSummary>('/devices', b),
  updateDevice: (id: number, b: Partial<{ hostname: string; type: string; room_id: number; notes: string | null }>) =>
    patch<DeviceDetail>(`/devices/${id}`, b),
  /** Which branch a server serves (null clears), and the default room for its new RDP clients. */
  setServesBranch: (id: number, b: { serves_branch_id: number | null; serves_room_id?: number | null }) =>
    patch<DeviceDetail>(`/devices/${id}`, b),
  /** Re-apply the placement rules to this server's RDP clients that have no room yet. */
  applyServesRule: (id: number, dryRun: boolean) => post<ServesRuleResult>(`/devices/${id}/serves-rule`, { dry_run: dryRun }),
  retireDevice: (id: number) => del<void>(`/devices/${id}`),
  discoveryStatus: () => get<DiscoveryStatus>('/discovery/status'),
  runDiscovery: () => post<{ run_id: string; started: boolean }>('/discovery/run'),

  // rdp
  rdpSessions: (q?: Query) => get<Paged<RdpSession>>('/rdp/sessions', q),
  rdpHistory: (q?: Query) => get<Paged<RdpSession>>('/rdp/history', q),
  rdpServers: () => get<{ items: RdpServer[]; as_of: string }>('/rdp/servers'),

  // login history
  logons: (q?: Query) => get<Paged<LogonEvent>>('/logons', q),

  // lines, firewalls, networks
  lines: () => get<{ items: Line[]; as_of: string }>('/lines'),
  line: (id: number) => get<Line>(`/lines/${id}`),
  lineMetrics: (id: number, metric: MetricKey, range: MetricRange) =>
    get<MetricSeries>(`/lines/${id}/metrics`, { metric, range }),
  firewalls: () => get<{ items: Firewall[]; as_of: string }>('/firewalls'),
  firewall: (id: number) => get<Firewall>(`/firewalls/${id}`),
  createFirewall: (b: FirewallInput) => post<Firewall>('/firewalls', b),
  updateFirewall: (id: number, b: FirewallInput) => patch<Firewall>(`/firewalls/${id}`, b),
  deleteFirewall: (id: number) => del<void>(`/firewalls/${id}`),
  testFirewall: (id: number) => post<FirewallTestResult>(`/firewalls/${id}/test`),
  updateLine: (id: number, b: Partial<Pick<Line, 'firewall_id' | 'firewall_port'>>) => patch<Line>(`/lines/${id}`, b),
  networks: () => get<{ items: Network[] }>('/networks'),

  // audit
  audit: (q?: Query) => get<Paged<AuditEntry>>('/audit', q),

  // security
  security: () => get<SecurityFleet>('/security'),
}
