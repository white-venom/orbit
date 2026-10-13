// A device's lifetime access history (GET /devices/{id}/access-history, backend app/access_history.py): every request
// to join Orbit, every decision on it and every change Orbit made by itself. Kept for good (no delete), so a PC deleted
// for good and installed again still shows its whole past. The install code appears by its name only, never the code
// itself; the addresses only for users who may read the audit log.
import { apiGet } from './api'
import type { StatusView } from './status'
import type { Ts } from './types'

export type AccessEvent =
  | 'requested'
  | 'rejoined'
  | 'setup_rerun'
  | 'found'
  | 'approved'
  | 'rejected'
  | 'retired'
  | 'restored'
  | 'purged'
  | 'added'

export interface AccessHistoryItem {
  id: number
  at: Ts
  event: AccessEvent
  /** The device's name at that time. */
  hostname: string
  /** The install code's name (never the code); null = no code. */
  install_code: string | null
  agent_version: string | null
  setup_version: string | null
  /** null for users without the audit log right. */
  source_ip: string | null
  /** The dashboard user for admin actions; AUTO_ACTOR for Orbit's own changes; "Orbit Setup" / "Orbit agent" for requests. */
  actor: string | null
  /** E.g. the room asked for or approved to, or why Orbit changed it by itself. */
  note: string | null
  /** Made from older records when the history started. */
  backfilled: boolean
}

export const accessHistoryApi = {
  list: (deviceId: number) => apiGet<{ items: AccessHistoryItem[]; total: number }>(`/devices/${deviceId}/access-history`),
}

/** The query key: under ['device', id], so whatever refreshes the device refreshes its history too. */
export const accessHistoryKey = (deviceId: number) => ['device', deviceId, 'access-history'] as const

export const ACCESS_EVENT: Record<AccessEvent, StatusView> = {
  requested: { kind: 'info', label: 'Asked to join' },
  rejoined: { kind: 'info', label: 'Asked to join again' },
  setup_rerun: { kind: 'info', label: 'Ran Orbit Setup again' },
  found: { kind: 'info', label: 'Found' },
  approved: { kind: 'ok', label: 'Approved' },
  added: { kind: 'ok', label: 'Added by hand' },
  rejected: { kind: 'warn', label: 'Rejected' },
  restored: { kind: 'info', label: 'Back on Pending' },
  retired: { kind: 'unknown', label: 'Retired' },
  purged: { kind: 'crit', label: 'Deleted for good' },
}

export const FROM_OLDER_RECORDS = 'From older records'
/** The backend's actor for a change Orbit made by itself (app/access_history.py AUTO_ACTOR). */
export const AUTO_ACTOR = 'Orbit (automatic)'

/** "Agent 0.3.2 · Setup 0.4.0", either part alone, or null when neither is known. */
export function versionsText(r: Pick<AccessHistoryItem, 'agent_version' | 'setup_version'>): string | null {
  const parts = [r.agent_version ? `Agent ${r.agent_version}` : null, r.setup_version ? `Setup ${r.setup_version}` : null]
  const text = parts.filter(Boolean).join(' · ')
  return text || null
}

/** The code column: the code's name; for an Orbit Setup request without one, "No code". */
export function codeText(r: Pick<AccessHistoryItem, 'event' | 'install_code' | 'actor'>): string | null {
  if (r.install_code) return r.install_code
  if ((r.event === 'requested' || r.event === 'rejoined' || r.event === 'setup_rerun') && r.actor === 'Orbit Setup')
    return 'No code'
  return null
}

/** Who did it: "Automatic" for Orbit's own changes, "By <name>" otherwise; null when not known. */
export function actorText(r: Pick<AccessHistoryItem, 'actor'>): string | null {
  if (!r.actor) return null
  return r.actor === AUTO_ACTOR ? 'Automatic' : `By ${r.actor}`
}

/** "as OLD-NAME" when the row's name at that time differs from the device's name today; null otherwise. */
export function formerName(r: Pick<AccessHistoryItem, 'hostname'>, current: string): string | null {
  const then = r.hostname.trim()
  return then && then.toLowerCase() !== current.trim().toLowerCase() ? `as ${then}` : null
}
