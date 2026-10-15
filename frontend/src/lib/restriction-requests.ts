// Phase 3: "Ask IT for USB access" requests from the Orbit tray icon (docs/api-contract.md "Restrictions";
// docs/policy-contract.md section 5). A PC user asks; IT approves (an unlock of USB storage) or declines here.
import { useQuery } from '@tanstack/react-query'
import { apiGet, apiPost } from './api'
import { durationLabel } from './restrictions'
import type { StatusView } from './status'
import type { Ts } from './types'

export type RequestState = 'pending' | 'approved' | 'declined' | 'expired'

export interface UsbRequest {
  id: number
  device_id: number
  hostname: string
  alias: string | null
  /** The person at the PC (request 103), not the name typed in the request; older backends: missing. */
  user_name?: string | null
  branch_name: string | null
  room_name: string | null
  username: string
  reason: string
  minutes: number
  state: RequestState
  created_at: Ts
  expires_at: Ts
  decided_by: string | null
  decided_at: Ts | null
  note: string | null
  unlock_id: number | null
  until: Ts | null
  active: boolean
  can_decide: boolean
  /** Name typed on the PC (not checked by Windows): true / false = that user has / has no open session now. */
  username_signed_in?: boolean | null
}

export interface UsbRequestList {
  items: UsbRequest[]
  pending: number
  as_of: Ts
}

const BASE = '/restrictions/requests'

export const requestsApi = {
  list: (status: 'pending' | 'history', deviceId?: number) =>
    apiGet<UsbRequestList>(BASE, { status, device_id: deviceId }),
  approve: (id: number, b: { minutes?: number; note?: string }) => apiPost<UsbRequest>(`${BASE}/${id}/approve`, b),
  decline: (id: number, b: { note?: string }) => apiPost<UsbRequest>(`${BASE}/${id}/decline`, b),
  count: () => apiGet<{ pending: number; as_of: Ts }>(`${BASE}/count`),
}

/** Waiting requests, refreshed every 30 seconds (the tab's count and the list). */
export const usePendingRequests = (enabled = true) =>
  useQuery({
    queryKey: ['restrictions', 'requests', 'pending'],
    queryFn: () => requestsApi.list('pending'),
    enabled,
    refetchInterval: 30_000,
  })

/** Only the number waiting for IT: the Restrictions nav badge (a cheap call, refreshed every 30 seconds). Deciding a
 *  request invalidates ['restrictions', 'requests'], which refreshes it at once. */
export const usePendingRequestCount = (enabled = true) =>
  useQuery({
    queryKey: ['restrictions', 'requests', 'count'],
    queryFn: requestsApi.count,
    enabled,
    refetchInterval: 30_000,
  })

export const requestStateView: Record<RequestState, StatusView> = {
  pending: { kind: 'warn', label: 'Waiting for IT' },
  approved: { kind: 'ok', label: 'Approved' },
  declined: { kind: 'unknown', label: 'Declined' },
  expired: { kind: 'unknown', label: 'No answer (expired)' },
}

/** How long IT may unlock: the asked time first, then the other lengths the tray offers, within the unlock limit. */
export function approveChoices(asked: number, max: number): { minutes: number; label: string }[] {
  const all = Array.from(new Set([asked, 15, 30, 60, 120, 240])).filter((m) => m >= 5 && m <= max)
  all.sort((a, b) => a - b)
  return all.map((m) => ({ minutes: m, label: m === asked ? `${durationLabel(m)} (asked)` : durationLabel(m) }))
}

/** "Expires in 12 min" / "Expired" for a waiting request. */
export function expiresText(expiresAt: string, now: number = Date.now()): string {
  const ms = Date.parse(expiresAt) - now
  if (Number.isNaN(ms) || ms <= 0) return 'Expired'
  return `Expires in ${Math.max(1, Math.ceil(ms / 60_000))} min`
}

/** The outcome of an answered request in words, e.g. "Unlocked until 14:30 by admin". */
export function outcomeText(r: UsbRequest, time: (ts: string) => string): string {
  if (r.state === 'approved') {
    const by = r.decided_by ? ` by ${r.decided_by}` : ''
    if (r.until) return r.active ? `Unlocked until ${time(r.until)}${by}` : `Unlocked${by}, ended ${time(r.until)}`
    return `Approved${by}`
  }
  if (r.state === 'declined') return `Declined${r.decided_by ? ` by ${r.decided_by}` : ''}${r.note ? `: ${r.note}` : ''}`
  if (r.state === 'expired') return 'Nobody answered within an hour'
  return 'Waiting for IT'
}
