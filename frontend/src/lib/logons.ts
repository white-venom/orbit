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
/** Windows checked a password (an admin prompt, a program asking for it): nobody signed in, so it stays quiet. */
export const passwordCheckStatus: StatusView = { kind: 'unknown', label: 'Password check' }
/** A wrong password typed inside a Remote Desktop session (its lock screen or an admin prompt). */
export const failedUnlockStatus: StatusView = { kind: 'crit', label: 'Wrong password' }

type BadgeFields = Pick<LogonEvent, 'event' | 'reconnect' | 'repeat_count' | 'password_check' | 'in_rdp_session'>

export function logonBadge(e: BadgeFields): StatusView {
  if (e.event === 'logon' && e.password_check) return passwordCheckStatus
  if (e.event === 'logon' && e.reconnect) {
    const n = e.repeat_count ?? 1
    return n > 1 ? { ...reconnectStatus, label: `Reconnected · ${n} times` } : reconnectStatus
  }
  if (e.event === 'failed' && e.in_rdp_session) return failedUnlockStatus
  return logonEventStatus[e.event]
}

/** Why a row reads the way it does (tooltip on its badge); null for a plain event. */
export function logonEventHint(e: BadgeFields & Pick<LogonEvent, 'at' | 'first_at'>): string | null {
  if (e.event === 'logon' && e.password_check)
    return 'A program asked for the password (for example a Windows admin prompt). Windows logs that as a logon that ends at once; nobody signed in.'
  if (e.event === 'logon' && e.reconnect) {
    const n = e.repeat_count ?? 1
    const first = e.first_at ? Date.parse(e.first_at) : NaN
    if (n > 1 && !Number.isNaN(first)) {
      const secs = Math.max(0, Math.round((Date.parse(e.at) - first) / 1000))
      return `Went back into the existing Remote Desktop session ${n} times within ${secs} s (Windows checks the password with a short extra logon each time)`
    }
    return 'Went back into an existing Remote Desktop session (Windows checks the password with a short extra logon)'
  }
  if (e.event === 'failed' && e.in_rdp_session)
    return "A wrong password inside this user's Remote Desktop session: on its lock screen, or in an admin prompt. Windows logs it like a logon at the machine itself."
  return null
}

/** Local logon types: console (2), unlock (7) and cached (11) logons without a network source. */
const LOCAL_TYPES = [2, 7, 11]

export type LogonSource =
  | { kind: 'remote'; host: string | null; ip: string | null; deviceId: number | null }
  /** Inside the user's Remote Desktop session on this machine: the session's client PC (unknown when unclear). */
  | { kind: 'session'; host: string | null; ip: string | null; deviceId: number | null }
  | { kind: 'local'; text: string }

/**
 * Where a logon came from. The backend drops a source host that is the device itself and names the device behind a
 * known source IP, so a remote logon shows the other PC; a wrong password names the PC of the Remote Desktop session it
 * happened in; a logon without any source at a console type was made at the machine itself.
 */
export function logonSource(
  e: Pick<LogonEvent, 'source_host' | 'source_ip' | 'source_device_id' | 'logon_type' | 'event' | 'in_rdp_session'>,
): LogonSource {
  if (e.event === 'failed' && e.in_rdp_session) {
    const s = e.in_rdp_session
    return { kind: 'session', host: s.client_name, ip: s.client_ip, deviceId: s.client_device_id }
  }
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

/** Orbit's own code for a Linux SSH logon (the Linux agent sends type 10 + method "ssh"; backend app/linux.py). */
export const SSH_LOGON_TYPE = 100

const LOGON_TYPE_LABELS: Record<number, string> = {
  2: 'Console',
  7: 'Unlock',
  10: 'Remote Desktop',
  11: 'Cached',
  [SSH_LOGON_TYPE]: 'Remote (SSH)',
}

/** The backend sends logon_type_label; this is the fallback when it is missing. */
export function logonTypeLabel(e: Pick<LogonEvent, 'logon_type' | 'logon_type_label'>): string {
  if (e.logon_type_label) return e.logon_type_label
  if (e.logon_type === null || e.logon_type === undefined) return DASH
  return LOGON_TYPE_LABELS[e.logon_type] ?? `Type ${e.logon_type}`
}

/** The tooltip of the logon type column: the Windows logon type number, or that it was SSH on a Linux device. */
export function logonTypeHint(logonType: number): string {
  return logonType === SSH_LOGON_TYPE ? 'SSH logon on a Linux device' : `Windows logon type ${logonType}`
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
