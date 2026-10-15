// Data used: per device and network card (agent counters) and per site (firewall logs).
// API: docs/api-contract.md "Data used"; backend app/data_usage.py, app/site_usage.py, routers/usage.py.
import { DASH, absoluteDate, shortDate } from './format'
import { purposeLabel } from './networks'
import type { DataTotals, DeviceType, NetworkPurpose, Ts } from './types'

export type UsageRange = '7d' | '30d'
export type SiteRange = 'today' | '7d' | '30d'
/** agent = network-card counters; demo = made-up numbers; none = no data for this device yet. */
export type UsageSource = 'agent' | 'demo' | 'none'
/** firewall = firewall traffic logs have arrived; none = never (explain how to turn them on). */
export type SiteSource = 'firewall' | 'demo' | 'none'

export interface DayUsage {
  day: string // IST day "2026-09-28"
  rx_bytes: number | null // null = no data that day (not 0)
  tx_bytes: number | null
}
export interface CardUsage {
  interface: string
  ip: string | null
  cidr: string | null
  network_name: string | null
  purpose: NetworkPurpose | null
  today: DataTotals | null
  total: DataTotals
}
export interface PurposeTotal {
  purpose: NetworkPurpose | null
  rx_bytes: number
  tx_bytes: number
}
export interface DeviceDataUsage {
  device_id: number
  range: UsageRange
  source: UsageSource
  as_of: Ts
  updated_at: Ts | null
  /** First IST day with data for this device; later than a period's first day = its history is shorter (a new PC). */
  first_day?: string | null
  today: DataTotals | null
  last_7d: DataTotals | null
  last_30d: DataTotals | null
  days: DayUsage[]
  cards: CardUsage[]
  purposes: PurposeTotal[]
}
export interface SiteTotals {
  rx_bytes: number
  tx_bytes: number
  sessions: number
}
export interface SiteUsage {
  site: string
  app: string | null
  category: string | null
  rx_bytes: number
  tx_bytes: number
  sessions: number
  share_pct: number
}
export interface DeviceSites {
  device_id: number
  range: SiteRange
  source: SiteSource
  as_of: Ts
  last_log_at: Ts | null
  total: SiteTotals
  items: SiteUsage[]
  more: number
}
export interface SiteSourceDevice {
  device_id: number | null
  hostname: string | null
  ip: string | null
  rx_bytes: number
  tx_bytes: number
}
export interface FleetSite extends SiteUsage {
  devices: number
  top_devices: SiteSourceDevice[]
}
export interface TopSource {
  device_id: number | null
  hostname: string | null
  user_name?: string | null
  ip: string | null
  branch_name: string | null
  room_name: string | null
  rx_bytes: number
  tx_bytes: number
  sessions: number
}
export interface FleetSites {
  range: SiteRange
  source: SiteSource
  as_of: Ts
  last_log_at: Ts | null
  total: SiteTotals
  items: FleetSite[]
  more: number
  top_devices: TopSource[]
}
export interface TopUser {
  device_id: number
  hostname: string
  user_name?: string | null
  type: DeviceType
  branch_name: string | null
  room_name: string | null
  rx_bytes: number
  tx_bytes: number
  purposes: PurposeTotal[]
}
export interface TopUsers {
  range: SiteRange
  source: UsageSource
  as_of: Ts
  items: TopUser[]
}

// ---- Formatting ------------------------------------------------------------------------------------------------

/** SI bytes (MASTER.md §9): 950 B, 80 MB, 1.2 GB, 3.4 TB. Unknown is a dash, never 0. */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return DASH
  const units = ['B', 'kB', 'MB', 'GB', 'TB', 'PB']
  let v = Math.max(0, bytes)
  let i = 0
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000
    i++
  }
  return `${i === 0 || v >= 100 ? Math.round(v) : v.toFixed(1)} ${units[i]}`
}

/** "↓ 1.2 GB ↑ 80 MB" (download first). */
export function downUp(t: { rx_bytes: number | null; tx_bytes: number | null } | null | undefined): string {
  if (!t) return DASH
  return `↓ ${formatBytes(t.rx_bytes)} ↑ ${formatBytes(t.tx_bytes)}`
}

/** Screen-reader / tooltip wording of downUp. */
export function downUpLabel(t: { rx_bytes: number | null; tx_bytes: number | null } | null | undefined): string {
  if (!t) return 'No data'
  return `${formatBytes(t.rx_bytes)} downloaded, ${formatBytes(t.tx_bytes)} uploaded`
}

export function totalBytes(t: { rx_bytes: number | null; tx_bytes: number | null } | null | undefined): number | null {
  if (!t) return null
  return (t.rx_bytes ?? 0) + (t.tx_bytes ?? 0)
}

/** Short purpose name for the split line ("Office", "Trading", "Not in a known network"). */
export function purposeShort(p: NetworkPurpose | null): string {
  if (p === null) return 'Other networks'
  if (p === 'unknown') return 'Network purpose not set'
  return purposeLabel[p].replace(/ LAN$/, '')
}

/** "Trading 38 GB · Office 1.2 GB": total bytes (both directions) per network purpose, biggest first. */
export function purposeSplit(purposes: PurposeTotal[]): string {
  return purposes
    .filter((p) => p.rx_bytes + p.tx_bytes > 0)
    .map((p) => `${purposeShort(p.purpose)} ${formatBytes(p.rx_bytes + p.tx_bytes)}`)
    .join(' · ')
}

/** Display name of a site key from the API. */
export function siteLabel(site: string): string {
  if (site === '(internal)') return 'Office network (internal)'
  if (site === '(other)') return 'Other sites'
  if (site === '(unknown)') return 'Unknown destination'
  return site
}

export function isSpecialSite(site: string): boolean {
  return site.startsWith('(')
}

/** "Streaming Media · YouTube" (whatever is known). */
export function siteDetail(s: { app: string | null; category: string | null }): string | null {
  const parts = [s.category, s.app].filter((x): x is string => !!x)
  return parts.length ? parts.join(' · ') : null
}

export const RANGE_LABEL: Record<SiteRange, string> = { today: 'Today', '7d': '7 days', '30d': '30 days' }

const IST_OFFSET_MS = (5 * 60 + 30) * 60 * 1000
const DAY_MS = 86_400_000

/** The IST calendar day ("2026-09-28") of a time. */
export function istDay(ts: string | number): string {
  const t = typeof ts === 'number' ? ts : Date.parse(ts)
  return new Date(t + IST_OFFSET_MS).toISOString().slice(0, 10)
}

/** The first IST day of a period that ends today: 7 days = today and the 6 days before. */
export function periodStart(range: UsageRange, today: string): string {
  const days = range === '7d' ? 7 : 30
  return new Date(Date.parse(`${today}T00:00:00Z`) - (days - 1) * DAY_MS).toISOString().slice(0, 10)
}

/** True when the device's data starts after the period's first day (a new PC): the total covers fewer days. */
export function isShortPeriod(range: UsageRange, firstDay: string | null | undefined, today: string): boolean {
  return !!firstDay && firstDay > periodStart(range, today)
}

/** A period total's label: "7 days", or "Since 28 Sep" when the history is shorter, so it never looks like a full week. */
export function periodLabel(range: UsageRange, firstDay: string | null | undefined, today: string): string {
  if (!firstDay || !isShortPeriod(range, firstDay, today)) return RANGE_LABEL[range]
  return `Since ${shortDate(`${firstDay}T00:00:00+05:30`)}`
}

/** The period totals to show next to "Today". With less than 7 days of history the 7 and 30 day totals are the same
 *  number ("Since 01 Oct" twice, QA 2026-10-04), so only the 30 day one is shown. */
export function periodRanges(firstDay: string | null | undefined, today: string): UsageRange[] {
  return isShortPeriod('7d', firstDay, today) ? ['30d'] : ['7d', '30d']
}

/** The note under the totals when the history is shorter than 30 days; null otherwise. */
export function shortHistoryNote(firstDay: string | null | undefined, today: string): string | null {
  if (!firstDay || !isShortPeriod('30d', firstDay, today)) return null
  const since = dayLabel(firstDay)
  return isShortPeriod('7d', firstDay, today)
    ? `Orbit has numbers for this device since ${since}, so the 7 and 30 day totals cover only those days.`
    : `Orbit has numbers for this device since ${since}, so the 30 day total covers only those days.`
}

/** Devices page preset ?sort=data_today (the Overview's "Top data users" link); anything else: no preset. */
export function readDataSort(v: string | null): 'data_today' | '' {
  return v === 'data_today' ? v : ''
}
export const DATA_SORT_LABEL = 'Most data used today'

// ---- Help texts (honest labels) ----------------------------------------------------------------------------------

export const DATA_USED_HINT =
  "All traffic of the device's network cards, counted by the Orbit agent: internet, but also office traffic such as Remote Desktop and file shares, and market data on trading networks. The split per network shows where it went. Exact internet use per website comes from the firewall (Sites)."

export const DATA_TODAY_HINT =
  "Data used today (IST) by the device's network cards: all traffic, not only internet. Updated every 15 minutes."

export const SITES_HINT =
  "From the firewall's traffic logs: bytes per website or service for this device's connections through the firewall. Traffic that never passes the firewall (same LAN) is not in it."

export const SITES_SETUP =
  "Per-site data comes from the firewall's traffic logs. Ask IT to connect the firewalls to Orbit and turn on traffic logging (setup guide 04, firewall preparation)."

/** Empty-state text for the device's card counters. */
export function noCountersText(d: { discovered_by?: string; type: DeviceType }): string {
  if (d.discovered_by === 'rdp' || d.discovered_by === 'scan' || d.discovered_by === 'manual')
    return 'Data used is counted by the Orbit agent, which is not installed on this device.'
  if (!['pc', 'shared_pc', 'server', 'rdp_server', 'rdp_client'].includes(d.type))
    return 'Orbit counts data used only on PCs and servers with the Orbit agent.'
  return 'No numbers yet. Orbit adds up the network cards every 15 minutes from the agent data (just installed, or the agent has not reported yet).'
}

const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']

/** An IST calendar day ("2026-09-28") as "28 Sep 2026", or with the weekday "Mon, 28 Sep" — fixed month names,
 *  never the "Sept" that the en-IN locale gives in some browsers. */
export function dayLabel(day: string, withWeekday = false): string {
  const at = `${day}T00:00:00+05:30`
  if (!withWeekday) return absoluteDate(at)
  return `${WEEKDAYS[new Date(`${day}T12:00:00Z`).getUTCDay()]}, ${shortDate(at)}`
}

/** Bar-chart rows: one per day, oldest first, with a short label ("28 Sep"). */
export function chartRows(days: DayUsage[]): { day: string; label: string; rx: number | null; tx: number | null }[] {
  return days.map((d) => ({
    day: d.day,
    label: shortDate(`${d.day}T00:00:00+05:30`),
    rx: d.rx_bytes,
    tx: d.tx_bytes,
  }))
}

/** Clean axis ticks for bytes: 0, 5 GB, 10 GB … */
export function formatAxisBytes(v: number): string {
  return v === 0 ? '0' : formatBytes(v)
}
