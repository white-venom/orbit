// A device's lifetime access history (GET /devices/{id}/access-history, backend app/access_history.py): every request
// to join Orbit and every admin decision on it. Kept for good (no delete), so a PC deleted for good and installed
// again still shows its whole past. The install code appears by its name only, never the code itself.
import { apiGet } from './api'
import type { StatusView } from './status'
import type { Ts } from './types'

export type AccessEvent = 'requested' | 'rejoined' | 'approved' | 'rejected' | 'retired' | 'restored' | 'purged' | 'added'

export interface AccessHistoryItem {
  id: number
  at: Ts
  event: AccessEvent
  hostname: string
  /** The install code's name (never the code); null = no code. */
  install_code: string | null
  agent_version: string | null
  setup_version: string | null
  source_ip: string | null
  /** The dashboard user for admin actions; "Orbit Setup" / "Orbit agent" for requests. */
  actor: string | null
  /** E.g. the room asked for or approved to. */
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
  approved: { kind: 'ok', label: 'Approved' },
  added: { kind: 'ok', label: 'Added by hand' },
  rejected: { kind: 'warn', label: 'Rejected' },
  restored: { kind: 'info', label: 'Back on Pending' },
  retired: { kind: 'unknown', label: 'Retired' },
  purged: { kind: 'crit', label: 'Deleted for good' },
}

export const FROM_OLDER_RECORDS = 'From older records'

/** "Agent 0.3.2 · Setup 0.4.0", either part alone, or null when neither is known. */
export function versionsText(r: Pick<AccessHistoryItem, 'agent_version' | 'setup_version'>): string | null {
  const parts = [r.agent_version ? `Agent ${r.agent_version}` : null, r.setup_version ? `Setup ${r.setup_version}` : null]
  const text = parts.filter(Boolean).join(' · ')
  return text || null
}

/** The code column: the code's name; for a request without one, "No code". */
export function codeText(r: Pick<AccessHistoryItem, 'event' | 'install_code' | 'actor'>): string | null {
  if (r.install_code) return r.install_code
  if ((r.event === 'requested' || r.event === 'rejoined') && r.actor === 'Orbit Setup') return 'No code'
  return null
}

/** Everything the history search looks in. */
export function accessSearchText(r: AccessHistoryItem): string {
  return [
    ACCESS_EVENT[r.event]?.label,
    r.hostname,
    r.install_code,
    r.agent_version,
    r.setup_version,
    r.source_ip,
    r.actor,
    r.note,
    r.backfilled ? FROM_OLDER_RECORDS : null,
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase()
}
