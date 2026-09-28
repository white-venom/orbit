// Login history helpers: event badges, logon type labels and the quick date ranges.
import { DASH } from './format'
import type { StatusView } from './status'
import type { LogonEvent, LogonEventKind } from './types'

/** Neutral colours for normal activity; only a failed logon is loud (MASTER.md §1). */
export const logonEventStatus: Record<LogonEventKind, StatusView> = {
  logon: { kind: 'info', label: 'Logged on' },
  logoff: { kind: 'unknown', label: 'Logged off' },
  failed: { kind: 'crit', label: 'Failed logon' },
  lock: { kind: 'unknown', label: 'Locked' },
  unlock: { kind: 'unknown', label: 'Unlocked' },
}

export const LOGON_EVENT_KINDS = Object.keys(logonEventStatus) as LogonEventKind[]

/** A Remote Desktop logon that only went back into an existing session. */
export const reconnectStatus: StatusView = { kind: 'info', label: 'Reconnected' }

export function logonBadge(e: Pick<LogonEvent, 'event' | 'reconnect'>): StatusView {
  return e.event === 'logon' && e.reconnect ? reconnectStatus : logonEventStatus[e.event]
}

/** Local logon types: console (2), unlock (7) and cached (11) logons without a network source. */
const LOCAL_TYPES = [2, 7, 11]

export type LogonSource =
  | { kind: 'remote'; host: string | null; ip: string | null; deviceId: number | null }
  | { kind: 'local'; text: string }

/**
 * Where a logon came from. The backend drops a source host that is the device itself and names the device behind a
 * known source IP, so a remote logon shows the other PC; a logon without any source at a console type was made at
 * the machine itself.
 */
export function logonSource(
  e: Pick<LogonEvent, 'source_host' | 'source_ip' | 'source_device_id' | 'logon_type' | 'event'>,
): LogonSource {
  if (e.source_host || e.source_ip)
    return { kind: 'remote', host: e.source_host, ip: e.source_ip, deviceId: e.source_device_id ?? null }
  if (e.logon_type !== null && LOCAL_TYPES.includes(e.logon_type)) return { kind: 'local', text: 'At the machine' }
  return { kind: 'local', text: DASH }
}

/** The account's domain, unless it only repeats the PC's own name (a local account on that PC). */
export function logonDomain(e: Pick<LogonEvent, 'domain' | 'hostname'>): string | null {
  if (!e.domain) return null
  return e.domain.trim().toUpperCase() === e.hostname.trim().toUpperCase() ? null : e.domain
}

const LOGON_TYPE_LABELS: Record<number, string> = {
  2: 'Console',
  7: 'Unlock',
  10: 'Remote Desktop',
  11: 'Cached',
}

/** The backend sends logon_type_label; this is the fallback when it is missing. */
export function logonTypeLabel(e: Pick<LogonEvent, 'logon_type' | 'logon_type_label'>): string {
  if (e.logon_type_label) return e.logon_type_label
  if (e.logon_type === null || e.logon_type === undefined) return DASH
  return LOGON_TYPE_LABELS[e.logon_type] ?? `Type ${e.logon_type}`
}

export type LogonRange = 'today' | '7d' | '30d'

export const LOGON_RANGES: { value: LogonRange; label: string }[] = [
  { value: 'today', label: 'Today' },
  { value: '7d', label: '7 days' },
  { value: '30d', label: '30 days' },
]

const IST_OFFSET_MS = (5 * 60 + 30) * 60 * 1000
const DAY_MS = 86_400_000

/** ISO start of the range. "Today" starts at midnight India time (Asia/Kolkata). */
export function logonRangeStart(range: LogonRange, now: number = Date.now()): string {
  if (range === 'today') {
    const istMidnight = Math.floor((now + IST_OFFSET_MS) / DAY_MS) * DAY_MS - IST_OFFSET_MS
    return new Date(istMidnight).toISOString().replace(/\.\d{3}Z$/, 'Z')
  }
  const days = range === '7d' ? 7 : 30
  return new Date(now - days * DAY_MS).toISOString().replace(/\.\d{3}Z$/, 'Z')
}
