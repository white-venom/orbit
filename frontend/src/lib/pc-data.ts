// PC data from agent 0.2.4 (Phase 2b) on the device page: the Activity tab (work hours and app usage per day), the
// Events tab (USB drives, crashes, admin changes), and the new hardware / security rows (monitors, keyboards and
// mice, printers, cable or Wi-Fi; disk encryption, local admins, screen lock, Windows Firewall).
// Types mirror docs/api-contract.md "Phase 2b"; the API calls live here, not in api.ts.
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { apiGet } from './api'
import { missingReason, type StatusView } from './status'
import type { Bitlocker, DeviceDetail, DeviceType, LocalAdmin, Monitor, NetworkLink, Printer, ScreenLock, Ts, WindowsFirewall } from './types'

export const PC_DATA_AGENT = '0.2.4'
export const NEEDS_AGENT_024 = 'Not reported yet (needs agent 0.2.4)'
/** Same limit as the backend's security rule (app/risk.py SCREEN_LOCK_MAX_MINUTES). */
export const SCREEN_LOCK_MAX_MINUTES = 15

// ---- API ------------------------------------------------------------------------------------------------------------

export interface AppSeconds {
  /** Process name, lower case, e.g. "excel". */
  app: string
  /** The program's description, e.g. "Microsoft Excel". */
  title: string | null
  seconds: number
}

export interface ActivityUser {
  username: string
  /** null without the "See work hours per user" right (the entry is there for its apps). */
  first_active_at: Ts | null
  last_active_at: Ts | null
  active_seconds: number | null
  idle_seconds: number | null
  /** Empty without the "See app usage per user" right; the top 10. */
  apps: AppSeconds[]
}

export interface ActivityDay {
  /** India (IST) day, "2026-09-30". */
  day: string
  totals: { users: number; first_active_at: Ts | null; last_active_at: Ts | null; active_seconds: number; idle_seconds: number }
  users: ActivityUser[]
}

export interface DeviceActivity {
  device_id: number
  /** The viewer sees per-user work hours (reports.work_hours). */
  work_hours: boolean
  /** The viewer sees per-user apps (reports.app_usage). */
  app_usage: boolean
  /** No data at all and the agent is older than 0.2.4. */
  needs_agent: boolean
  last_update: Ts | null
  /** Today first; every day of the range is listed. */
  days: ActivityDay[]
}

export type DeviceEventKind = 'usb_connected' | 'usb_removed' | 'usb_at_boot' | 'usb_unseen' | 'bsod' | 'app_crash' | 'app_hang' | 'admin_added' | 'admin_removed' | 'hw_changed'

export interface DeviceEventItem {
  id: number
  at: Ts
  kind: DeviceEventKind
  title: string
  detail: Record<string, string | number | boolean | string[] | null>
}

export interface DeviceEventList {
  items: DeviceEventItem[]
  /** Matching the kind filter. */
  total: number
  /** Every kind of this device, unfiltered. */
  counts: Partial<Record<DeviceEventKind, number>>
  needs_agent: boolean
}

export const ACTIVITY_DAYS = [7, 14, 30] as const
export type ActivityDays = (typeof ACTIVITY_DAYS)[number]
export const EVENTS_PAGE = 50

export const pcDataApi = {
  activity: (deviceId: number, days: number) => apiGet<DeviceActivity>(`/devices/${deviceId}/activity`, { days }),
  events: (deviceId: number, kinds: DeviceEventKind[], limit: number, offset: number) =>
    apiGet<DeviceEventList>(`/devices/${deviceId}/events`, { kind: kinds.join(',') || undefined, limit, offset }),
}

export const useDeviceActivity = (deviceId: number, days: number) =>
  useQuery({
    queryKey: ['device-activity', deviceId, days],
    queryFn: () => pcDataApi.activity(deviceId, days),
    placeholderData: keepPreviousData,
    staleTime: 60_000,
    refetchInterval: 5 * 60_000, // the agent sends new totals every 5 minutes
  })

export const useDeviceEvents = (deviceId: number, kinds: DeviceEventKind[], limit: number, offset = 0) =>
  useQuery({
    queryKey: ['device-events', deviceId, kinds.join(','), limit, offset],
    queryFn: () => pcDataApi.events(deviceId, kinds, limit, offset),
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  })

// ---- agent version / "not reported" -------------------------------------------------------------------------------

/** True when an agent version like "0.2.4" is at least `min` (unknown or odd versions: false). */
export function agentAtLeast(version: string | null | undefined, min: string = PC_DATA_AGENT): boolean {
  const parse = (v: string) => {
    const m = /^(\d{1,4})\.(\d{1,4})\.(\d{1,6})$/.exec(v.trim())
    return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null
  }
  const have = parse(version ?? '')
  const want = parse(min)
  if (!have || !want) return false
  for (let i = 0; i < 3; i++) if (have[i] !== want[i]) return have[i] > want[i]
  return true
}

const PC_DATA_TYPES: DeviceType[] = ['pc', 'server', 'rdp_server', 'shared_pc', 'rdp_client']

/** The device runs (or should run) the Windows agent, so the Activity and Events tabs apply. */
export function hasPcDataTabs(d: Pick<DeviceDetail, 'type' | 'discovered_by'>): boolean {
  return PC_DATA_TYPES.includes(d.type) && d.discovered_by !== 'rdp' && d.discovered_by !== 'scan'
}

/** The agent already sends the 0.2.4 fields (any of them), or its version says it will. */
export function reportsPcData(d: Pick<DeviceDetail, 'agent_version' | 'hardware' | 'security'>): boolean {
  const hw = d.hardware
  const sec = d.security
  return (
    agentAtLeast(d.agent_version) ||
    hw.network_link != null ||
    hw.monitors != null ||
    sec.bitlocker != null ||
    sec.firewall != null ||
    sec.screen_lock != null
  )
}

/** Why a 0.2.4 field is empty: offline / no agent / "needs agent 0.2.4" / not reported yet. */
export function pcDataMissing(d: DeviceDetail): string {
  const why = missingReason(d)
  if (why !== 'Not reported yet') return why
  return reportsPcData(d) ? 'Not reported yet' : NEEDS_AGENT_024
}

// ---- hardware ---------------------------------------------------------------------------------------------------

/** "HP" + "HP ProDesk 600 G3" → "HP ProDesk 600 G3": the maker once, even when the model repeats it (any case);
 *  "" when neither is known. The maker counts as repeated only as a whole word ("HP" is not in "HPE …"). */
export function makerAndModel(manufacturer: string | null | undefined, model: string | null | undefined): string {
  const maker = manufacturer?.trim() ?? ''
  const mdl = model?.trim() ?? ''
  if (maker && mdl.toLowerCase().startsWith(maker.toLowerCase()) && !/[A-Za-z0-9]/.test(mdl.charAt(maker.length)))
    return `${maker} ${mdl.slice(maker.length).trim()}`.trim()
  return [maker, mdl].filter(Boolean).join(' ')
}

/** "Dell P2419H · 2021 · serial CN0ABC": the maker once, even when the model repeats it. */
export function monitorText(m: Monitor): string {
  const name = makerAndModel(m.manufacturer, m.model)
  const parts = [name || 'Monitor']
  if (m.year) parts.push(String(m.year))
  if (m.serial) parts.push(`serial ${m.serial}`)
  return parts.join(' · ')
}

/** "1 monitor" / "3 monitors"; "" when the count is not known. */
export function monitorsCountText(n: number | null | undefined): string {
  if (n === null || n === undefined || n < 1) return ''
  return n === 1 ? '1 monitor' : `${n} monitors`
}

/** One session's screens: "2 screens: 1920×1080, 1920×1080"; "" when none were reported. */
export function screensText(screens: { w: number; h: number }[] | null | undefined): string {
  if (!screens || screens.length === 0) return ''
  const sizes = screens.map((s) => `${s.w}×${s.h}`).join(', ')
  return screens.length === 1 ? `1 screen: ${sizes}` : `${screens.length} screens: ${sizes}`
}

/** "HID Keyboard Device" or "2 keyboards: A, B". */
export function namesText(items: { name: string }[], many: string): string {
  if (items.length === 0) return `No ${many}`
  if (items.length === 1) return items[0].name
  return `${items.length} ${many}: ${items.map((i) => i.name).join(', ')}`
}

/** Short flags of a printer: Default, Network / USB or local, Shared. */
export function printerFlags(p: Printer): string[] {
  const out: string[] = []
  if (p.default) out.push('Default')
  out.push(p.network ? 'Network' : /^USB/i.test(p.port ?? '') ? 'USB' : 'Local')
  if (p.shared) out.push('Shared')
  return out
}

/** "Connected by Wi-Fi (Orbit-Office, 72 %)", "Cable", "Cable and Wi-Fi (...)", "No network card up". */
export function linkText(link: NetworkLink): string {
  const w = link.wifi
  const bits = w ? [w.ssid, w.signal_pct != null ? `${w.signal_pct} %` : null, w.band].filter(Boolean).join(', ') : ''
  const wifi = bits ? `Wi-Fi (${bits})` : 'Wi-Fi'
  if (link.kind === 'wifi') return `Connected by ${wifi}`
  if (link.kind === 'both') return `Cable and ${wifi}`
  if (link.kind === 'ethernet') return 'Cable'
  return 'No network card up'
}

/** A weak Wi-Fi signal is worth a warning (dropped trading or RDP sessions). */
export function wifiSignalStatus(link: NetworkLink): StatusView | null {
  const s = link.wifi?.signal_pct
  if (link.kind === 'ethernet' || link.kind === 'none' || s == null) return null
  if (s < 40) return { kind: 'warn', label: 'Weak signal' }
  return null
}

// ---- security ---------------------------------------------------------------------------------------------------

/** Disk encryption (BitLocker on the system drive) as a badge plus one short line. */
export function bitlockerView(b: Bitlocker): { status: StatusView; note: string | null } {
  if (b.reason === 'not_installed') return { status: { kind: 'warn', label: 'Off' }, note: 'BitLocker is not installed on this Windows' }
  if (b.system_drive === 'on') {
    const sys = b.volumes.find((v) => v.protection === 'on')
    return { status: { kind: 'ok', label: 'On' }, note: sys ? [sys.status, sys.method].filter(Boolean).join(' · ') || null : null }
  }
  if (b.system_drive === 'off') return { status: { kind: 'warn', label: 'Off' }, note: 'The system drive is not encrypted' }
  const why = b.reason === 'access_denied' ? 'The agent was not allowed to read it' : 'The agent could not read it'
  return { status: { kind: 'unknown', label: 'Unknown' }, note: why }
}

/** Screen lock: on after N minutes (warning above the limit), off, or unknown. */
export function screenLockView(s: ScreenLock): { status: StatusView; note: string | null } {
  const source = s.source === 'policy' ? 'Set by policy' : s.source === 'user' ? "The user's own setting" : null
  if (s.enabled === true) {
    const minutes = s.timeout_seconds != null ? Math.max(1, Math.ceil(s.timeout_seconds / 60)) : null
    if (minutes != null && minutes > SCREEN_LOCK_MAX_MINUTES)
      return { status: { kind: 'warn', label: `After ${minutes} min` }, note: `Longer than ${SCREEN_LOCK_MAX_MINUTES} minutes. ${source ?? ''}`.trim() }
    return { status: { kind: 'ok', label: minutes != null ? `On, after ${minutes} min` : 'On' }, note: source }
  }
  if (s.enabled === false) {
    const some = s.users_checked && s.users_without_lock && s.users_without_lock < s.users_checked
    return {
      status: { kind: 'warn', label: 'Off' },
      note: some
        ? `${s.users_without_lock} of ${s.users_checked} signed-in users have no screen lock`
        : 'The screen never locks by itself',
    }
  }
  return { status: { kind: 'unknown', label: 'Unknown' }, note: 'Nobody was signed in when the agent looked, or it could not read it' }
}

export const FIREWALL_PROFILES = [
  { key: 'domain', label: 'Domain' },
  { key: 'private', label: 'Private' },
  { key: 'public', label: 'Public' },
] as const

export function firewallProfileStatus(fw: WindowsFirewall, key: 'domain' | 'private' | 'public'): StatusView {
  const v = fw[key]
  const label = FIREWALL_PROFILES.find((p) => p.key === key)?.label ?? key
  if (v === true) return { kind: 'ok', label: `${label}: on` }
  if (v === false) return { kind: fw.active?.includes(key) ? 'crit' : 'warn', label: `${label}: off` }
  return { kind: 'unknown', label: `${label}: unknown` }
}

export const ADMIN_SOURCE_LABEL: Record<LocalAdmin['source'], string> = {
  local: 'This PC',
  domain: 'Domain',
  azure: 'Azure AD',
  unknown: 'Deleted or unknown account',
}

// ---- activity -----------------------------------------------------------------------------------------------------

/** "Today", "Yesterday", or "Mon 28 Sep" for an IST day. */
export function activityDayLabel(day: string, today: string): string {
  if (day === today) return 'Today'
  const t = Date.parse(`${today}T00:00:00Z`)
  const d = Date.parse(`${day}T00:00:00Z`)
  if (!Number.isNaN(t) && !Number.isNaN(d) && t - d === 86_400_000) return 'Yesterday'
  const [y, m, dd] = day.split('-').map(Number)
  const wd = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][new Date(Date.UTC(y, m - 1, dd)).getUTCDay()]
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
  return `${wd} ${String(dd).padStart(2, '0')} ${months[m - 1] ?? '?'}`
}

/** Totals of a range: days with activity, and the active / idle seconds added up. A day counts only when its active
 *  time shows as at least one minute ("0m" days, e.g. only signed in and idle, don't count: QA 2026-10-04). */
export function activitySummary(days: ActivityDay[]): { daysActive: number; active: number; idle: number } {
  let daysActive = 0
  let active = 0
  let idle = 0
  for (const d of days) {
    if (Math.round(d.totals.active_seconds / 60) > 0) daysActive++
    active += d.totals.active_seconds
    idle += d.totals.idle_seconds
  }
  return { daysActive, active, idle }
}

/** The most used apps over days and users (the range's summary line; the per-user lists are the top 10 each). */
export function topApps(days: ActivityDay[], limit = 5): AppSeconds[] {
  const byApp = new Map<string, AppSeconds>()
  for (const day of days) {
    for (const u of day.users) {
      for (const a of u.apps) {
        const cur = byApp.get(a.app)
        if (cur) cur.seconds += a.seconds
        else byApp.set(a.app, { ...a })
      }
    }
  }
  return [...byApp.values()].sort((a, b) => b.seconds - a.seconds || a.app.localeCompare(b.app)).slice(0, limit)
}

// ---- events -------------------------------------------------------------------------------------------------------

export const EVENT_KIND_LABEL: Record<DeviceEventKind, string> = {
  usb_connected: 'USB plugged in',
  usb_removed: 'USB unplugged',
  usb_at_boot: 'USB plugged in while off',
  usb_unseen: 'USB plugged in and removed',
  bsod: 'Blue screen',
  app_crash: 'App crash',
  app_hang: 'App not responding',
  admin_added: 'Admin added',
  admin_removed: 'Admin removed',
  hw_changed: 'Hardware changed',
}

export const EVENT_KIND_STATUS: Record<DeviceEventKind, StatusView['kind']> = {
  usb_connected: 'info',
  usb_removed: 'info',
  usb_at_boot: 'warn',
  usb_unseen: 'warn',
  bsod: 'crit',
  app_crash: 'warn',
  app_hang: 'unknown',
  admin_added: 'warn',
  admin_removed: 'info',
  hw_changed: 'warn',
}

export const EVENT_FILTERS: { key: string; label: string; kinds: DeviceEventKind[] }[] = [
  { key: 'all', label: 'All', kinds: [] },
  { key: 'usb', label: 'USB', kinds: ['usb_connected', 'usb_removed', 'usb_at_boot', 'usb_unseen'] },
  { key: 'crashes', label: 'Crashes', kinds: ['bsod', 'app_crash', 'app_hang'] },
  { key: 'admins', label: 'Admin changes', kinds: ['admin_added', 'admin_removed'] },
  { key: 'hardware', label: 'Hardware changes', kinds: ['hw_changed'] },
]

/** How many events a filter covers, from the unfiltered counts. */
export function filterCount(counts: DeviceEventList['counts'], kinds: DeviceEventKind[]): number {
  const all = Object.values(counts).reduce<number>((s, n) => s + (n ?? 0), 0)
  return kinds.length === 0 ? all : kinds.reduce((s, k) => s + (counts[k] ?? 0), 0)
}

const DETAIL_LABEL: Record<string, string> = {
  vendor: 'Maker',
  model: 'Model',
  serial: 'Serial number',
  size_gb: 'Size',
  code: 'Stop code',
  name: 'Name',
  app: 'Program',
  version: 'Version',
  module: 'Failing module',
  exception_code: 'Error code',
  path: 'Path',
  dump_file: 'Crash dump',
  kind: 'Account type',
  source: 'Account',
  removed: 'Removed',
  added: 'Added',
  ram_before_gb: 'RAM before (GB)',
  ram_after_gb: 'RAM after (GB)',
  class: 'Kind',
  product: 'Model',
  vid: 'USB vendor id',
  pid: 'USB product id',
  unique_serial: 'Serial is unique',
  size_bytes: 'Size',
  drive: 'Drive',
  label: 'Volume name',
  fs: 'File system',
  user: 'User',
  window_from: 'Not seen before',
  window_to: 'Seen by',
  power_on: 'Found after',
}
const USB_POWER_ON_LABEL: Record<string, string> = {
  boot: 'Start-up',
  fast_startup: 'Start-up (Fast Startup)',
  sleep: 'Sleep',
  hibernate: 'Hibernate',
}
const USB_KINDS: DeviceEventKind[] = ['usb_connected', 'usb_removed', 'usb_at_boot', 'usb_unseen']
const USB_SOURCE_LABEL: Record<string, string> = {
  log: 'Windows event log',
  boot: 'Check at boot',
  registry: 'Windows device history',
  live: 'Live check',
}
const HIDDEN_DETAIL = new Set(['parameters', 'severity', 'what'])
// Already in the event's title ("Blue screen: stop code 0x1A (MEMORY_MANAGEMENT)", "EXCEL.EXE crashed", ...).
const IN_TITLE: Partial<Record<DeviceEventKind, string[]>> = {
  usb_connected: ['source'],
  bsod: ['code', 'name'],
  app_crash: ['app'],
  app_hang: ['app'],
  admin_added: ['name'],
  admin_removed: ['name'],
}

/** The detail lines of an event, with plain labels ("Size 62.5 GB"), without what the title already says. */
export function eventDetailRows(e: DeviceEventItem): [string, string][] {
  const out: [string, string][] = []
  const skip = IN_TITLE[e.kind] ?? []
  for (const [k, v] of Object.entries(e.detail ?? {})) {
    if (v === null || v === undefined || v === '' || HIDDEN_DETAIL.has(k) || skip.includes(k)) continue
    if (Array.isArray(v) && v.length === 0) continue
    let text = Array.isArray(v) ? v.join(', ') : String(v)
    const usb = USB_KINDS.includes(e.kind)
    // New rows carry `name` (in the title, with the maker); 0.2.4 rows have only vendor + model, so keep the maker there.
    const hasName = typeof e.detail?.name === 'string' && e.detail.name !== ''
    if (usb && (k === 'name' || (k === 'vendor' && hasName) || (k === 'unique_serial' && v === true))) continue
    if (usb && k === 'source') {
      out.push(['Found by', USB_SOURCE_LABEL[String(v)] ?? String(v)])
      continue
    }
    if (usb && k === 'size_bytes' && typeof v === 'number') text = `${Math.round(v / 1e8) / 10} GB`
    if (usb && k === 'power_on') text = USB_POWER_ON_LABEL[String(v)] ?? text
    if (usb && k === 'unique_serial' && v === false) text = 'No (Windows made up the id)'
    if (k === 'size_gb' && typeof v === 'number') text = `${v} GB`
    if (k === 'source' && (e.kind === 'admin_added' || e.kind === 'admin_removed'))
      text = ADMIN_SOURCE_LABEL[v as LocalAdmin['source']] ?? text
    if (k === 'kind' && (v === 'user' || v === 'group')) text = v === 'user' ? 'User' : 'Group'
    out.push([DETAIL_LABEL[k] ?? k.replace(/_/g, ' '), text])
  }
  return out
}
