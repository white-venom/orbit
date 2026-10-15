// Helpers for the logged-in users view (agent item orbit.users): formatting and the stacked
// per-user bars on the RDP page. Unknown values render as an em dash, never as 0.
import { DASH, formatDuration, relativeTime } from './format'
import { isRdpOnly, type StatusView } from './status'
import type { DeviceType, DiscoveredBy, DeviceUser, Process, UserApp, UserLoad } from './types'

interface SessionTimes {
  state: 'active' | 'idle' | 'disconnected'
  logon_at?: string | null
  connect_at?: string | null
  disconnect_at?: string | null
  last_input_at?: string | null
}

function laterTs(a: string | null | undefined, b: string | null | undefined): string | null {
  if (!a) return b ?? null
  if (!b) return a
  return Date.parse(b) > Date.parse(a) ? b : a
}

/** Request 108: a disconnected session says "Last used 3h ago" (its disconnect time, or the last input when that is
 *  newer); an active or idle one says "Connected for 2h 5m" (since connect, else logon). null when no time is known. */
export function sessionTimeText(s: SessionTimes, now: number = Date.now()): string | null {
  if (s.state === 'disconnected') {
    const last = laterTs(s.disconnect_at, s.last_input_at)
    return last ? `Last used ${relativeTime(last, now)}` : null
  }
  const since = s.connect_at ?? s.logon_at
  if (!since || Number.isNaN(Date.parse(since))) return null
  return `Connected for ${formatDuration((now - Date.parse(since)) / 1000)}`
}

const USER_TYPES: DeviceType[] =['pc', 'server', 'rdp_server', 'shared_pc', 'rdp_client']

/** Windows machines with the Orbit agent report who is logged in; agentless and network devices don't. */
export function hasUsersView(d: { type: DeviceType; discovered_by?: DiscoveredBy }): boolean {
  return USER_TYPES.includes(d.type) && !isRdpOnly(d)
}

/** Memory in MB (as Windows counts it) → "812 MB" / "3.2 GB". */
export function formatMemMb(mb: number | null | undefined): string {
  if (mb === null || mb === undefined) return DASH
  if (mb < 1000) return `${Math.round(mb)} MB`
  const gb = mb / 1024
  return `${gb >= 100 ? Math.round(gb) : gb.toFixed(1)} GB`
}

/** Bytes per second → "0 B/s", "340 KB/s", "1.2 MB/s". */
export function formatBytesRate(bps: number | null | undefined): string {
  if (bps === null || bps === undefined) return DASH
  const units = ['B/s', 'KB/s', 'MB/s', 'GB/s']
  let v = Math.max(0, bps)
  let i = 0
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000
    i++
  }
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`
}

/** "12.5%" for small shares, "45%" for big ones, em dash when unknown. */
export function formatShare(v: number | null | undefined): string {
  if (v === null || v === undefined) return DASH
  return v < 10 ? `${v.toFixed(1)}%` : `${Math.round(v)}%`
}

/** Sum of the known values; null when none is known (never a made-up 0). */
export function sumKnown(values: (number | null | undefined)[]): number | null {
  const known = values.filter((v): v is number => v !== null && v !== undefined)
  return known.length ? known.reduce((s, v) => s + v, 0) : null
}

/** What the CPU / disk / GPU values are an average over: "the last minute", "the last 3 minutes", "a 2-second sample". */
export function measuredOver(windowS: number | null | undefined): string {
  if (windowS === null || windowS === undefined || windowS >= 45) {
    if (windowS && windowS >= 90) return `the last ${Math.round(windowS / 60)} minutes`
    return 'the last minute'
  }
  return `a ${Math.max(1, Math.round(windowS))}-second sample`
}

/** The State column of a session whose screen is locked (Windows lock / unlock events): "Locked" and "locked 12 min"
 * under it. null when it isn't locked, the lock is not known, or the session is disconnected (that state says more). */
export function lockedView(
  u: Pick<DeviceUser, 'locked_at' | 'state'>,
  now: number,
): { status: StatusView; since: string } | null {
  if (!u.locked_at || u.state === 'disconnected') return null
  const at = Date.parse(u.locked_at)
  if (Number.isNaN(at)) return null
  return { status: { kind: 'unknown', label: 'Locked' }, since: `locked ${formatDuration(Math.max(0, (now - at) / 1000))}` }
}

/** Busiest CPU first, then memory; stable by session id. */
export function sortUsersByCpu<T extends Pick<DeviceUser, 'cpu_pct' | 'mem_mb' | 'session_id'>>(users: T[]): T[] {
  return [...users].sort(
    (a, b) => (b.cpu_pct ?? -1) - (a.cpu_pct ?? -1) || (b.mem_mb ?? -1) - (a.mem_mb ?? -1) || a.session_id - b.session_id,
  )
}

/** Program names without ".exe": the first few, plus how many more. */
export function appsSummary(apps: UserApp[], shown = 3): { names: string[]; rest: number } {
  const names = apps.slice(0, shown).map((a) => appName(a.name))
  return { names, rest: Math.max(0, apps.length - names.length) }
}

export function appName(name: string): string {
  return name.replace(/\.exe$/i, '')
}

/** Busiest CPU first, then memory, then name. Unknown values sort last. */
export function sortByCpu<T extends { name: string; cpu_pct: number | null; mem_mb: number | null }>(xs: T[]): T[] {
  return [...xs].sort(
    (a, b) => (b.cpu_pct ?? -1) - (a.cpu_pct ?? -1) || (b.mem_mb ?? -1) - (a.mem_mb ?? -1) || a.name.localeCompare(b.name),
  )
}

/** Rows for the "+N" list of a user's apps: name, how many copies, CPU and RAM. Busiest CPU first. */
export function appItems(apps: UserApp[]): { key: string; label: string; detail: string }[] {
  return sortByCpu(apps).map((a, i) => ({
    key: `${a.name}-${i}`,
    label: appName(a.name),
    detail: [a.count > 1 ? `${a.count} running` : null, `CPU ${formatShare(a.cpu_pct)}`, `RAM ${formatMemMb(a.mem_mb)}`]
      .filter(Boolean)
      .join(' · '),
  }))
}

/** Rows for the "+N" list of an RDP session's programs: name, window title, CPU and RAM when known. */
export function processItems(procs: Process[]): { key: string; label: string; detail: string }[] {
  return sortByCpu(procs).map((p, i) => ({
    key: `${p.name}-${i}`,
    label: appName(p.name),
    detail: [
      p.title,
      p.cpu_pct !== null ? `CPU ${formatShare(p.cpu_pct)}` : null,
      p.mem_mb !== null ? `RAM ${formatMemMb(p.mem_mb)}` : null,
    ]
      .filter(Boolean)
      .join(' · '),
  }))
}

export type ChartSlot = 1 | 2 | 3 | 4 | 5

export interface StackSegment {
  key: string
  label: string
  /** Percent of the whole machine. */
  value: number
  /** Chart colour slot, in fixed order: users 1..4, "others" always 5. */
  slot: ChartSlot
}

/**
 * Stacked-bar segments for one metric. Users are ranked by CPU (then RAM) for both bars, so a user
 * keeps the same colour in the CPU and the RAM bar: the top `named` users get slots 1..named, the
 * rest share one "others" segment (slot 5). Zero values are left out.
 */
export function stackSegments(loads: UserLoad[], metric: 'cpu' | 'ram', named = 4): StackSegment[] {
  const value = (l: UserLoad) => Math.max(0, (metric === 'cpu' ? l.cpu_pct : l.mem_pct) ?? 0)
  const ranked = [...loads].sort(
    (a, b) => (b.cpu_pct ?? 0) - (a.cpu_pct ?? 0) || (b.mem_pct ?? 0) - (a.mem_pct ?? 0) || a.session_id - b.session_id,
  )
  const segs: StackSegment[] = ranked
    .slice(0, named)
    // The rank keeps keys unique even if two entries share a session id.
    .map((l, i) => ({ key: `s${l.session_id}-${i}`, label: l.username, value: value(l), slot: (i + 1) as ChartSlot }))
    .filter((s) => s.value > 0)
  const rest = ranked.slice(named)
  const restValue = rest.reduce((s, l) => s + value(l), 0)
  if (restValue > 0) {
    segs.push({
      key: 'others',
      label: rest.length === 1 ? '1 other user' : `${rest.length} other users`,
      value: restValue,
      slot: 5,
    })
  }
  return segs
}

/** Sum of the segments, capped at 100. */
export function stackTotal(segs: StackSegment[]): number {
  return Math.min(100, segs.reduce((s, x) => s + x.value, 0))
}
