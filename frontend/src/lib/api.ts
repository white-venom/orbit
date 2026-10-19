import type { PurgeResult } from './device-purge'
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
  IdentityAction,
  IgnoredDevice,
  LogIntake,
  ImportLayoutResult,
  Line,
  LineInput,
  LineList,
  LogonEvent,
  MetricKey,
  MetricRange,
  MetricSeries,
  Network,
  NetworkInput,
  NetworkPurpose,
  Overview,
  Paged,
  PermissionInfo,
  PlaceByNameResult,
  PurposeUsage,
  RdpServer,
  RdpSession,
  Room,
  SecurityFleet,
  ServesRuleResult,
  StepUpState,
  SwitchSnmp,
  User,
} from './types'
import { StepUpGate, stepUpStore, STEP_UP_CANCELLED, STEP_UP_CANCELLED_MESSAGE, STEP_UP_REQUIRED, type StepUpPrompt } from './step-up'
import type { AgentPlatform, AgentRollout, AgentRolloutInput, AgentUpdatesPage, AutoSettings, AutoUpdates } from './agent-updates'
import type { AgentInstallerInfo, AgentInstallerLink } from './install-agent'
import type { NetworkDevices } from './network-devices'
import { isProxyFailure, isUpdatingResponse, reportBackendFailure, reportBackendOk, reportUpdatingResponse } from './updating'
import type { DeviceDataUsage, DeviceSites, FleetSites, SiteRange, TopUsers, UsageRange } from './data-usage'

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

// ---- "Confirm it's you" (step-up) --------------------------------------------------------------------------
// Any request the server answers with 403 step_up_required (super admin changes, agent updates, every Phase 2
// control action) opens one shared password dialog; after it the request is sent again, once. Pages need no code
// for it. The dialog mounts itself on first use in its own React root, so no page or App change is needed.

let hostMounted = false
async function showStepUpDialog(): Promise<boolean> {
  if (!hostMounted) {
    const [{ createElement }, { createRoot }, { StepUpHost }] = await Promise.all([
      import('react'),
      import('react-dom/client'),
      import('@/components/step-up-dialog'),
    ])
    const el = document.createElement('div')
    el.id = 'orbit-step-up'
    document.body.appendChild(el)
    createRoot(el).render(createElement(StepUpHost))
    hostMounted = true
  }
  return stepUpStore.open()
}

let stepUpPrompt: StepUpPrompt = showStepUpDialog
const stepUpGate = new StepUpGate(() => stepUpPrompt())

/** Replaces how the confirmation is asked (tests). */
export function setStepUpPrompt(fn: StepUpPrompt) {
  stepUpPrompt = fn
}

const needsStepUp = (e: unknown) => e instanceof ApiError && e.status === 403 && e.code === STEP_UP_REQUIRED
const stepUpCancelled = () => new ApiError(403, STEP_UP_CANCELLED_MESSAGE, STEP_UP_CANCELLED)

function request<T>(method: string, path: string, body?: unknown, query?: Query): Promise<T> {
  // Sign-in, sign-out and the confirmation itself never go through the gate. The sign-in options (a super admin's
  // PATCH /auth/options needs "Confirm it's you") do.
  if (path.startsWith('/auth/') && path !== '/auth/options') return send<T>(method, path, body, query)
  return stepUpGate.run(() => send<T>(method, path, body, query), needsStepUp, stepUpCancelled)
}

async function send<T>(method: string, path: string, body?: unknown, query?: Query): Promise<T> {
  let res: Response
  try {
    res = await fetch(`/api${path}${qs(query)}`, {
      method,
      credentials: 'same-origin',
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    })
  } catch (e) {
    // The server can't be reached (it is restarting, or the network dropped): lib/updating.ts checks /api/health
    // before the UpdatingOverlay shows anything. An aborted request is ignored there.
    reportBackendFailure(e)
    throw e
  }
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
  // Caddy's maintenance answer shows the overlay at once; a proxy's bare 502/504 only starts a health check; any
  // other answer (also the backend's own 502/503/504 with a code) means the backend is up.
  if (isUpdatingResponse(res.status, data)) reportUpdatingResponse()
  else if (isProxyFailure(res.status, data)) reportBackendFailure()
  else reportBackendOk()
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

/**
 * The same helpers for feature modules (lib/jobs.ts, lib/power.ts, lib/remote.ts, ...), so each Phase 2 feature
 * keeps its API calls and types in its own file. They go through the step-up gate like everything else.
 */
export const apiGet = get
export const apiPost = post
export const apiPatch = patch
export const apiPut = <T>(p: string, b: unknown) => request<T>('PUT', p, b)
export const apiDelete = del

export const api = {
  // auth
  /** `remember`: "Remember me on this computer" (send it with the 2FA step too). */
  login: (b: { username: string; password: string; totp_code?: string; remember?: boolean }) =>
    post<{ user: User }>('/auth/login', b),
  logout: () => post<void>('/auth/logout'),
  me: () => get<User>('/auth/me'),
  changePassword: (b: { current_password: string; new_password: string }) => post<void>('/auth/change-password', b),
  totpSetup: () => post<{ secret: string; otpauth_uri: string }>('/auth/totp/setup'),
  totpEnable: (code: string) => post<void>('/auth/totp/enable', { code }),
  /** Turning 2-step verification off needs the password and a current code. */
  totpDisable: (password: string, code: string) => post<void>('/auth/totp/disable', { password, code }),
  /** "Confirm it's you": a 5-minute grant for this browser session (lib/step-up.ts asks for it when needed). */
  stepUp: (b: { password: string } | { totp_code: string }) => post<{ expires_at: string }>('/auth/step-up', b),
  stepUpState: () => get<StepUpState>('/auth/step-up'),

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
  createRoom: (b: { branch_id: number; name: string; code: string; kind?: Room['kind'] }) => post<Room>('/rooms', b),
  updateRoom: (id: number, b: Partial<{ name: string; code: string; branch_id: number; kind: Room['kind'] }>) =>
    patch<Room>(`/rooms/${id}`, b),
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
  /** `hostname`: an optional new name (e.g. for a printer the network scan listed by its IP). */
  approve: (id: number, b: { room_id: number; type?: string; hostname?: string; category_id?: number | null }) =>
    post<DeviceSummary>(`/devices/${id}/approve`, b),
  /** Scan-found unknown devices: hide from Pending (the scan keeps it hidden), list, and bring back. */
  ignoreDevice: (id: number) => post<IgnoredDevice>(`/devices/${id}/ignore`),
  restoreDevice: (id: number) => post<DeviceSummary>(`/devices/${id}/restore`),
  ignoredDevices: () => get<Paged<IgnoredDevice>>('/devices/ignored'),
  /** `types`: the type per device id from the Pending page's select (ids not listed keep their type). */
  approveBulk: (b: {
    ids: number[]
    room_id?: number
    use_naming_rule: boolean
    types?: Record<number, DeviceType>
    /** Category per device id (null = none); ids not listed keep what Orbit Setup sent. */
    categories?: Record<number, number | null>
  }) =>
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
  updateDevice: (id: number, b: Partial<{ hostname: string; type: string; room_id: number; notes: string | null; category_id: number | null }>) =>
    patch<DeviceDetail>(`/devices/${id}`, b),
  /** Which branch a server serves (null clears), and the default room for its new RDP clients. */
  setServesBranch: (id: number, b: { serves_branch_id: number | null; serves_room_id?: number | null }) =>
    patch<DeviceDetail>(`/devices/${id}`, b),
  /** Re-apply the placement rules to this server's RDP clients that have no room yet. */
  applyServesRule: (id: number, dryRun: boolean) => post<ServesRuleResult>(`/devices/${id}/serves-rule`, { dry_run: dryRun }),
  /** Request 120: the optional reason goes to the audit log and the device's history. */
  retireDevice: (id: number, reason?: string) =>
    reason?.trim() ? request<void>('DELETE', `/devices/${id}`, { reason: reason.trim() }) : del<void>(`/devices/${id}`),
  /** Undo a Retire within about a minute: the device comes back as it was (409 undo_expired after that). */
  undoRetire: (id: number) => post<DeviceSummary>(`/devices/${id}/undo-retire`),
  /** Request 116: the PC's updater checks Orbit now (through MeshCentral) instead of within 15 minutes. */
  agentCheckNow: (id: number) => post<{ started: boolean; message: string }>(`/devices/${id}/agent/check-now`),
  /** Delete a RETIRED device and all its related rows (super admin + "confirm it's you"; the hostname must match). */
  purgeDevice: (id: number, confirm_hostname: string) =>
    post<PurgeResult>(`/devices/${id}/purge`, { confirm_hostname }),
  /** An admin's decision when another agent claims to be this device (needs devices.manage + "confirm it's you"). */
  resolveIdentity: (id: number, b: { action: IdentityAction; claim_id?: number }) =>
    post<DeviceDetail>(`/devices/${id}/identity`, b),
  discoveryStatus: () => get<DiscoveryStatus>('/discovery/status'),
  runDiscovery: () => post<{ run_id: string; started: boolean }>('/discovery/run'),

  // rdp
  rdpSessions: (q?: Query) => get<Paged<RdpSession>>('/rdp/sessions', q),
  rdpHistory: (q?: Query) => get<Paged<RdpSession>>('/rdp/history', q),
  rdpServers: () => get<{ items: RdpServer[]; as_of: string }>('/rdp/servers'),

  // login history
  logons: (q?: Query) => get<Paged<LogonEvent>>('/logons', q),

  // lines, firewalls, networks
  lines: () => get<LineList>('/lines'),
  line: (id: number) => get<Line>(`/lines/${id}`),
  lineMetrics: (id: number, metric: MetricKey, range: MetricRange) =>
    get<MetricSeries>(`/lines/${id}/metrics`, { metric, range }),
  firewalls: () => get<{ items: Firewall[]; as_of: string; intake?: LogIntake | null }>('/firewalls'),
  firewall: (id: number) => get<Firewall>(`/firewalls/${id}`),
  createFirewall: (b: FirewallInput) => post<Firewall>('/firewalls', b),
  updateFirewall: (id: number, b: FirewallInput) => patch<Firewall>(`/firewalls/${id}`, b),
  deleteFirewall: (id: number) => del<void>(`/firewalls/${id}`),
  testFirewall: (id: number) => post<FirewallTestResult>(`/firewalls/${id}/test`),
  updateLine: (id: number, b: Partial<LineInput>) => patch<Line>(`/lines/${id}`, b),
  createLine: (b: LineInput) => post<Line>('/lines', b),
  deleteLine: (id: number) => del<void>(`/lines/${id}`),
  networks: () => get<{ items: Network[]; purposes?: PurposeUsage[] }>('/networks'),
  networkDevices: () => get<NetworkDevices>('/networks/devices'),
  updateNetwork: (id: number, b: NetworkInput & { purpose?: NetworkPurpose }) => patch<Network>(`/networks/${id}`, b),
  createNetwork: (b: NetworkInput & { cidr: string }) => post<Network>('/networks', b),
  deleteNetwork: (id: number) => del<void>(`/networks/${id}`),

  // audit
  audit: (q?: Query) => get<Paged<AuditEntry>>('/audit', q),

  // security
  security: () => get<SecurityFleet>('/security'),

  // agent updates (super admin only)
  agentUpdates: () => get<AgentUpdatesPage>('/agent-updates'),
  createAgentRollout: (b: AgentRolloutInput) => post<AgentRollout>('/agent-updates/rollouts', b),
  pauseAgentRollout: (id: number) => post<AgentRollout>(`/agent-updates/rollouts/${id}/pause`),
  resumeAgentRollout: (id: number) => post<AgentRollout>(`/agent-updates/rollouts/${id}/resume`),
  setAgentRolloutPercent: (id: number, percent: number) => patch<AgentRollout>(`/agent-updates/rollouts/${id}`, { percent }),
  resetAgentIdentity: (deviceId: number) => post<void>(`/agent-updates/devices/${deviceId}/reset-identity`),
  // Automatic updates (super admin; turning on, Resume and "Next stage now" ask "confirm it's you")
  saveAgentAuto: (b: AutoSettings) => apiPut<AutoUpdates>('/agent-updates/auto', b),
  pauseAgentAuto: (platform: AgentPlatform) => post<AutoUpdates>(`/agent-updates/auto/${platform}/pause`),
  resumeAgentAuto: (platform: AgentPlatform) => post<AutoUpdates>(`/agent-updates/auto/${platform}/resume`),
  advanceAgentAuto: (platform: AgentPlatform) => post<AutoUpdates>(`/agent-updates/auto/${platform}/advance`),

  // agent installer for PCs without the agent (devices.manage)
  agentInstaller: () => get<AgentInstallerInfo>('/agent-installer'),
  /** A 1-hour download link that works on the PC without signing in (audited, like the download). */
  agentInstallerLink: (deviceId?: number) => post<AgentInstallerLink>('/agent-installer/link', { device_id: deviceId ?? null }),
  /** Direct download with the session (a normal link, so the browser saves the file). */
  agentInstallerDownloadUrl: (deviceId?: number) => `/api/agent-installer/download${deviceId ? `?device_id=${deviceId}` : ''}`,

  // data used (devices.view): per network card (agent counters), per site (firewall logs), top users
  deviceDataUsage: (id: number, range: UsageRange) => get<DeviceDataUsage>(`/devices/${id}/data-usage`, { range }),
  deviceSites: (id: number, range: SiteRange) => get<DeviceSites>(`/devices/${id}/sites`, { range }),
  fleetSites: (range: SiteRange, limit = 25) => get<FleetSites>('/sites', { range, limit }),
  topDataUsers: (q: { range?: SiteRange; limit?: number; kind?: 'pcs' | 'all' }) => get<TopUsers>('/usage/top', q),
}
