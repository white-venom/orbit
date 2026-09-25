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
