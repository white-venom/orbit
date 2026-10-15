// Reports (Phase 2b): work hours, app usage and the compliance report. Types mirror docs/api-contract.md "Reports";
// the API calls live here, not in api.ts. Dates are India (IST) days, "YYYY-MM-DD", both ends included.
import { useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import { apiGet, apiPatch } from './api'
import type { DeviceState as RestrictionState } from './restrictions'
import type { DeviceType, Ts } from './types'

// ---- filters -------------------------------------------------------------------------------------------------------

export type PeriodKey = 'today' | 'week' | 'month' | 'custom'

export interface ReportFilters {
  from: string
  to: string
  branchId: number | null
  roomId: number | null
  /** "Contains", any case. */
  username: string
}

export const PERIODS: { key: PeriodKey; label: string }[] = [
  { key: 'today', label: 'Today' },
  { key: 'week', label: 'This week' },
  { key: 'month', label: 'This month' },
  { key: 'custom', label: 'Custom' },
]

const IST_OFFSET_MS = 5.5 * 3600_000
const DAY_MS = 86_400_000
const pad2 = (n: number) => String(n).padStart(2, '0')
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

function istDate(ms: number): Date {
  return new Date(ms + IST_OFFSET_MS) // read with getUTC*
}

function isoDay(d: Date): string {
  return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}`
}

/** Today in India, "2026-09-30". */
export function istToday(now: number = Date.now()): string {
  return isoDay(istDate(now))
}

/** The IST days of a period: today; this week (Monday to today); this month (the 1st to today). */
export function periodRange(key: Exclude<PeriodKey, 'custom'>, now: number = Date.now()): { from: string; to: string } {
  const today = istDate(now)
  const to = isoDay(today)
  if (key === 'today') return { from: to, to }
  if (key === 'week') {
    const back = (today.getUTCDay() + 6) % 7 // Monday = 0
    return { from: isoDay(new Date(today.getTime() - back * DAY_MS)), to }
  }
  return { from: `${today.getUTCFullYear()}-${pad2(today.getUTCMonth() + 1)}-01`, to }
}

/** Which period a from / to pair is (custom when it matches none). */
export function periodOf(from: string, to: string, now: number = Date.now()): PeriodKey {
  for (const key of ['today', 'week', 'month'] as const) {
    const r = periodRange(key, now)
    if (r.from === from && r.to === to) return key
  }
  return 'custom'
}

/** "30 Sep 2026", or "28 Sep – 30 Sep 2026" (the year once when both days share it). */
export function periodLabel(from: string, to: string): string {
  const fmt = (s: string, withYear: boolean) => {
    const [y, m, d] = s.split('-').map(Number)
    return `${pad2(d)} ${MONTHS[m - 1] ?? '?'}${withYear ? ` ${y}` : ''}`
  }
  if (from === to) return fmt(from, true)
  const sameYear = from.slice(0, 4) === to.slice(0, 4)
  return `${fmt(from, !sameYear)} – ${fmt(to, true)}`
}

/** Checks a custom range before it is sent (the server checks it too). `maxDays`: the report's limit. */
export function rangeError(from: string, to: string, maxDays = 366): string | null {
  const ok = /^\d{4}-\d{2}-\d{2}$/
  if (!ok.test(from) || !ok.test(to)) return 'Pick a start and an end date'
  if (to < from) return 'The end date is before the start date'
  const days = (Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / DAY_MS + 1
  if (days > maxDays) return `Pick at most ${maxDays} days`
  return null
}

export function reportQuery(f: ReportFilters, extra: Record<string, number | null | undefined> = {}): Record<string, string | number> {
  const q: Record<string, string | number> = { from: f.from, to: f.to }
  if (f.branchId !== null) q.branch_id = f.branchId
  if (f.roomId !== null) q.room_id = f.roomId
  if (f.username.trim()) q.username = f.username.trim()
  for (const [k, v] of Object.entries(extra)) if (v !== null && v !== undefined) q[k] = v
  return q
}

function readId(v: string | null): number | null {
  const n = Number(v)
  return v && Number.isInteger(n) && n > 0 ? n : null
}

const DAY = /^\d{4}-\d{2}-\d{2}$/

/** The report filters from the URL (default: today), and a setter that keeps the rest of the URL. */
export function useReportFilters(): {
  filters: ReportFilters
  period: PeriodKey
  error: string | null
  update: (next: Record<string, string | null>) => void
} {
  const [params, setParams] = useSearchParams()
  const today = periodRange('today')
  const fromRaw = params.get('from')
  const toRaw = params.get('to')
  const from = fromRaw && DAY.test(fromRaw) ? fromRaw : today.from
  const to = toRaw && DAY.test(toRaw) ? toRaw : fromRaw && DAY.test(fromRaw) ? fromRaw : today.to
  const filters: ReportFilters = {
    from,
    to,
    branchId: readId(params.get('branch')),
    roomId: readId(params.get('room')),
    username: params.get('user') ?? '',
  }
  // "Custom" stays chosen while the dates are being picked, even when they happen to match a period.
  const period = params.get('period') === 'custom' ? 'custom' : periodOf(from, to)

  const update = useCallback(
    (next: Record<string, string | null>) => {
      // Live URL, not `params` from the last render, so quick successive changes don't undo each other.
      const p = new URLSearchParams(window.location.search)
      for (const [k, v] of Object.entries(next)) {
        if (v === null || v === '') p.delete(k)
        else p.set(k, v)
      }
      setParams(p, { replace: true })
    },
    [setParams],
  )
  return { filters, period, error: rangeError(filters.from, filters.to), update }
}

function withQuery(path: string, q: Record<string, string | number>): string {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(q)) p.set(k, String(v))
  const s = p.toString()
  return s ? `${path}?${s}` : path
}

// ---- formatting ----------------------------------------------------------------------------------------------------

/** "7h 05m", "45m", "0m": hours can pass 24 in a range total. */
export function hoursText(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return '—'
  const total = Math.max(0, Math.round(seconds / 60))
  const h = Math.floor(total / 60)
  const m = total % 60
  return h > 0 ? `${h}h ${pad2(m)}m` : `${m}m`
}

/** "09:12" in India time, or "—". */
export function istClock(ts: Ts | null | undefined): string {
  if (!ts) return '—'
  const t = Date.parse(ts)
  if (Number.isNaN(t)) return '—'
  const d = istDate(t)
  return `${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}`
}

/** "Mon 28 Sep" for a report day. */
export function dayLabel(day: string): string {
  const [y, m, d] = day.split('-').map(Number)
  const wd = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][new Date(Date.UTC(y, m - 1, d)).getUTCDay()]
  return `${wd} ${pad2(d)} ${MONTHS[m - 1] ?? '?'}`
}

export const ACTIVE_NOTE = 'Active = keyboard or mouse used within 5 minutes; needs agent 0.2.4.'

// ---- work hours ----------------------------------------------------------------------------------------------------

export interface WorkRow {
  day: string
  username: string
  device_id: number
  hostname: string
  alias: string | null
  branch_name: string | null
  room_name: string | null
  first_active_at: Ts | null
  last_active_at: Ts | null
  active_seconds: number
  idle_seconds: number
  /** The person at the PC (request 103); `username` is who was active. Older backends: missing. */
  user_name?: string | null
}

export interface WorkUser {
  username: string
  days_present: number
  pcs: string[]
  first_day: string | null
  last_day: string | null
  /** "09:12" IST, averaged over the days present. */
  avg_start: string | null
  avg_end: string | null
  active_seconds: number
  idle_seconds: number
  avg_active_seconds: number
}

export interface WorkHours {
  start: string
  end: string
  as_of: Ts
  rows: WorkRow[]
  total_rows: number
  /** More rows than the page gets; the Excel file has all of them. */
  truncated: boolean
  users: WorkUser[]
  note: string
}

export const getWorkHours = (f: ReportFilters) => apiGet<WorkHours>('/reports/work-hours', reportQuery(f))
export const workHoursExcelUrl = (f: ReportFilters) => withQuery('/api/reports/work-hours.xlsx', reportQuery(f))

/** Active share of the time signed in (0..100), or null without any time. */
export function activeShare(active: number, idle: number): number | null {
  const total = active + idle
  return total > 0 ? Math.round((active / total) * 100) : null
}

// ---- app usage -----------------------------------------------------------------------------------------------------

export interface AppTotal {
  /** Process name, e.g. "excel". */
  app: string
  /** Product name, e.g. "Microsoft Excel". */
  title: string | null
  seconds: number
  users: number
  pcs: number
}

export interface UserApps {
  username: string
  seconds: number
  app_count: number
  apps: { app: string; title: string | null; seconds: number }[]
}

export interface AppUsage {
  start: string
  end: string
  as_of: Ts
  total_seconds: number
  apps: AppTotal[]
  more_apps: number
  users: UserApps[]
  note: string
}

export const getAppUsage = (f: ReportFilters) => apiGet<AppUsage>('/reports/app-usage', reportQuery(f))
export const appUsageExcelUrl = (f: ReportFilters) => withQuery('/api/reports/app-usage.xlsx', reportQuery(f))

/** The name to show for an app: its product name, else the process name. */
export function appName(a: { app: string; title: string | null }): string {
  return a.title?.trim() || a.app
}

/** Bar widths for the top-apps list: share of the biggest app (0..100). */
export function barWidths(apps: { seconds: number }[]): number[] {
  const max = Math.max(0, ...apps.map((a) => a.seconds))
  return apps.map((a) => (max > 0 ? Math.max(1, Math.round((a.seconds / max) * 100)) : 0))
}

// ---- compliance ----------------------------------------------------------------------------------------------------

// Linux devices (os_family "linux") get their own updates (packages), encryption (LUKS), firewall and sudo members;
// the Windows-only checks (antivirus, screen lock, Windows activation) are "not_applicable" for them.
export type UpdatesState = 'up_to_date' | 'pending' | 'overdue' | 'unknown'
export type AvState = 'ok' | 'off' | 'outdated' | 'none' | 'not_reported' | 'not_applicable'
export type EncryptionState = 'on' | 'off' | 'unknown' | 'not_reported'
export type AdminsState = 'ok' | 'too_many' | 'unknown' | 'not_reported'
export type LockState = 'ok' | 'off' | 'long' | 'unknown' | 'not_reported' | 'not_applicable'
export type FirewallState = 'on' | 'off' | 'unknown' | 'not_reported'
export type ActivationState = 'licensed' | 'not_licensed' | 'unknown' | 'not_applicable'

export interface ComplianceDevice {
  id: number
  hostname: string
  alias: string | null
  /** The person at the PC (request 103); older backends: missing. */
  user_name?: string | null
  type: DeviceType
  branch_name: string | null
  room_name: string | null
  assigned_user: string | null
  department: string | null
  asset_tag: string | null
  serial: string
  manufacturer: string | null
  model: string | null
  cpu: string | null
  ram_gb: number | null
  disk_gb: number | null
  os_name: string | null
  os_build: string | null
  /** Older backends: missing. */
  os_family?: 'windows' | 'linux' | null
  ips: string[]
  last_seen_at: Ts | null
  reporting: boolean
  agent_version: string | null
  updates: { pending: number | null; last_installed_at: Ts | null; state: UpdatesState }
  antivirus: { state: AvState; name: string | null }
  encryption: {
    state: EncryptionState
    /** Linux: drive = the mount point, status = the device, method "LUKS". */
    volumes: { drive: string; protection: 'on' | 'off' | 'unknown'; status: string | null; method: string | null }[]
  }
  local_admins: { state: AdminsState; count: number | null; members: { name: string; kind: 'user' | 'group'; source: string }[] }
  screen_lock: { state: LockState; minutes: number | null }
  /** Linux: its own firewall (tool: ufw, firewalld...), no profiles. */
  firewall: { state: FirewallState; off_profiles: string[]; profiles: Record<string, boolean | null>; tool?: string | null }
  activation: ActivationState
  risky_ports: { port: number; name: string; severity: 'critical' | 'warning' | 'info'; protos: string[]; process: string }[]
  logins: number
  failed_logins: number
  login_users: number
  last_login_at: Ts | null
}

export interface ComplianceSummary {
  devices: number
  /** Linux devices among `devices` (older backends: missing). */
  linux?: number
  by_type: Record<string, number>
  os: { name: string; count: number }[]
  not_reporting: number
  updates: Record<UpdatesState, number>
  antivirus: Record<AvState, number>
  encryption: Record<EncryptionState, number>
  local_admins: Record<AdminsState, number>
  screen_lock: Record<LockState, number>
  firewall: Record<FirewallState, number>
  activation: Record<ActivationState, number>
  logins: number
  failed_logins: number
  risky_port_devices: number
  risky_port_critical: number
}

/** Phase 3: one device that gets a restriction policy (Windows, approved, Orbit agent). */
export interface ComplianceRestrictionDevice {
  id: number
  hostname: string
  alias: string | null
  /** The person at the PC (request 103); older backends: missing. */
  user_name?: string | null
  type: DeviceType
  branch_name: string | null
  room_name: string | null
  profile: string | null
  profile_source: string
  state: RestrictionState
  /** Changes into drift or conflict in the last `drift_days` days. */
  drift_count: number
  /** The settings in drift or conflict now (labels). */
  drifting: string[]
  active_unlocks: { setting: string; setting_label: string; until: Ts }[]
  checked_at: Ts | null
  silent_since: Ts | null
}

export interface ComplianceRestrictions {
  drift_days: number
  unlock_days: number
  summary: Record<RestrictionState | 'devices' | 'not_applicable' | 'drift_changes' | 'active_unlocks' | 'unlocks', number>
  devices: ComplianceRestrictionDevice[]
}

export interface Compliance {
  as_of: Ts
  firm_name: string
  generated_by: string
  /** "All branches", or the user's branches and rooms. */
  scope: string
  login_days: number
  not_reporting_hours: number
  max_local_admins: number
  screen_lock_max_minutes: number
  can_edit_firm_name: boolean
  summary: ComplianceSummary
  devices: ComplianceDevice[]
  logins: { device_id: number; hostname: string; username: string; logins: number; failed: number; last_login_at: Ts | null }[]
  /** Phase 3 restriction compliance (older backends: missing). */
  restrictions?: ComplianceRestrictions | null
}

export const getCompliance = () => apiGet<Compliance>('/reports/compliance')
export const COMPLIANCE_EXCEL_URL = '/api/reports/compliance.xlsx'
export const setFirmName = (firmName: string) => apiPatch<{ firm_name: string }>('/reports/settings', { firm_name: firmName })

export const complianceText = {
  updates: { up_to_date: 'Up to date', pending: 'Pending', overdue: 'Overdue', unknown: 'Not reported' },
  antivirus: {
    ok: 'On and up to date',
    off: 'Off',
    outdated: 'Out of date',
    none: 'None found',
    not_reported: 'Not reported',
    not_applicable: 'Not applicable (Linux)',
  },
  encryption: { on: 'Encrypted', off: 'Not encrypted', unknown: 'Could not read', not_reported: 'Not reported' },
  admins: { ok: 'OK', too_many: 'Too many', unknown: 'Could not read', not_reported: 'Not reported' },
  lock: {
    ok: 'OK',
    off: 'Off',
    long: 'Too long',
    unknown: 'Could not read',
    not_reported: 'Not reported',
    not_applicable: 'Not applicable (Linux)',
  },
  firewall: { on: 'On', off: 'Off', unknown: 'Could not read', not_reported: 'Not reported' },
} as const

/** "Head Office → Accounts", "Head Office", or "No room yet". */
export function placeText(d: { branch_name: string | null; room_name: string | null }): string {
  if (!d.branch_name) return 'No room yet'
  return d.room_name ? `${d.branch_name} → ${d.room_name}` : d.branch_name
}

/** The rows of each problem table on the compliance page (only the devices with that problem). */
export function complianceProblems(devices: ComplianceDevice[]) {
  return {
    patches: devices.filter((d) => d.updates.state === 'pending' || d.updates.state === 'overdue'),
    antivirus: devices.filter((d) => d.antivirus.state === 'off' || d.antivirus.state === 'outdated'),
    encryption: devices.filter((d) => d.encryption.state === 'off'),
    admins: devices.filter((d) => d.local_admins.state === 'too_many'),
    lockFirewall: devices.filter(
      (d) => d.screen_lock.state === 'off' || d.screen_lock.state === 'long' || d.firewall.state === 'off',
    ),
    riskyPorts: devices.filter((d) => d.risky_ports.length > 0),
    notReporting: devices.filter((d) => !d.reporting),
  }
}
