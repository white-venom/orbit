// The outside door (request 71): PCs on other networks reach Orbit through the office's ONE forwarded port, each with
// its own certificate (backend app/door.py, docs/setup/outside-door-safety.md). API calls, types and the small rules
// the Firewalls page panel and the device page card use.
import { useQuery } from '@tanstack/react-query'
import { apiDelete, apiGet, apiPatch, apiPost, apiPut } from './api'
import type { StatusView } from './status'
import type { Ts } from './types'

export interface DoorReasonCount {
  reason: string
  label: string
  count: number
}

export interface DoorRefused {
  ip: string
  count: number
  last_at: Ts | null
  reasons: DoorReasonCount[]
}

export interface DoorBlock {
  ip: string
  until: Ts
  level: number
  duration_minutes: number
  reason: string
  times: number
  first_blocked_at: Ts
  last_blocked_at: Ts
}

export interface DoorGuard {
  seen_at: Ts
  running: boolean
  version: string
  up_seconds: number
  open: number
  accepted: number
  refused: number
  blocked_refused: number
  listen: string
}

export interface DoorStatus {
  /** Switched on in Settings > Outside door. Off (the default since 23 Oct 2026): the panels hide themselves. */
  enabled: boolean
  ready: boolean
  ca: { fingerprint: string; not_after: Ts; subject: string } | null
  ca_error: string | null
  guard: DoorGuard | null
  tunnels_open: number
  pcs_connected: number
  certificates: { active: number; pcs: number; used_7d: number; revoked: number; expiring_30d: number }
  refused_24h: number
  addresses_24h: number
  top_refused: DoorRefused[]
  blocked: DoorBlock[]
  never_block: string[]
  rules: { block_after: number; window_minutes: number; block_steps_minutes: number[]; cert_days: number; renew_days: number }
  can_unblock: boolean
  can_edit_never_block: boolean
}

export type DoorCertState = 'active' | 'expired' | 'revoked'

export interface DoorCertificate {
  id: number
  serial: string
  fingerprint: string
  hostname: string
  device_id: number | null
  key_type: string
  state: DoorCertState
  issued_at: Ts
  not_after: Ts
  renew_from: Ts
  revoked_at: Ts | null
  revoked_by: string | null
  revoked_reason: string | null
  last_used_at: Ts | null
  last_ip: string | null
  uses: number
}

/** none: never used the door; active: has a valid certificate; revoked: an admin cut it off (no new certificate
 * until "Allow again"); revoked_auto / expired: its certificates ended by themselves (retired, new identity, time). */
export type DeviceDoorState = 'none' | 'active' | 'expired' | 'revoked' | 'revoked_auto'

export interface DeviceDoor {
  enabled: boolean
  state: DeviceDoorState
  blocked: boolean
  blocked_at: Ts | null
  blocked_by: string | null
  blocked_reason: string | null
  last_used_at: Ts | null
  last_ip: string | null
  tunnels_open: number
  certificates: DoorCertificate[]
  can_revoke: boolean
  can_allow: boolean
}

export const doorApi = {
  status: () => apiGet<DoorStatus>('/door/status'),
  /** Super admins: the on / off switch (Settings > Outside door). */
  settings: () => apiGet<{ enabled: boolean }>('/door/settings'),
  /** Super admins; needs "Confirm it's you" (asked by lib/api.ts). */
  setEnabled: (enabled: boolean) => apiPatch<{ enabled: boolean }>('/door/settings', { enabled }),
  device: (id: number) => apiGet<DeviceDoor>(`/devices/${id}/door`),
  /** Cuts the PC off at once (no "Confirm it's you": it only takes access away). */
  revoke: (id: number, reason: string) => apiPost<DeviceDoor>(`/devices/${id}/door/revoke`, { reason }),
  /** Super admins; needs "Confirm it's you" (asked by lib/api.ts). */
  allow: (id: number) => apiPost<DeviceDoor>(`/devices/${id}/door/allow`, {}),
  /** firewall.control; needs "Confirm it's you". */
  unblock: (ip: string) => apiDelete<void>(`/door/blocks/${encodeURIComponent(ip)}`),
  /** Super admins; needs "Confirm it's you". */
  setNeverBlock: (addresses: string[]) => apiPut<{ addresses: string[] }>('/door/never-block', { addresses }),
}

export const useDoorStatus = (enabled = true) =>
  useQuery({ queryKey: ['door-status'], queryFn: doorApi.status, enabled, refetchInterval: 30_000, staleTime: 15_000 })

export const useDoorSettings = (enabled = true) =>
  useQuery({ queryKey: ['door-settings'], queryFn: doorApi.settings, enabled })

export const useDeviceDoor =(id: number, enabled = true) =>
  useQuery({ queryKey: ['device-door', id], queryFn: () => doorApi.device(id), enabled, refetchInterval: 60_000, staleTime: 30_000 })

/** The door as a whole: open (the guard reports), closed (no guard), or not ready (no CA). */
export function doorView(s: DoorStatus): StatusView & { text: string } {
  if (!s.ready) {
    return {
      kind: 'crit',
      label: 'Not ready',
      text: `Orbit has no door CA${s.ca_error ? ` (${s.ca_error})` : ''}, so it can't sign certificates for PCs outside. Restoring the backup's door-ca, or restarting the stack, makes one.`,
    }
  }
  if (!s.guard) {
    return {
      kind: 'unknown',
      label: 'Closed',
      text: 'The door has never been turned on: port 8444 on the Orbit host is closed and nothing outside reaches Orbit. Office PCs are not affected.',
    }
  }
  if (!s.guard.running) {
    return {
      kind: 'warn',
      label: 'Closed',
      text: 'The door guard has stopped reporting, so port 8444 is closed: PCs outside the office can\'t reach Orbit until it runs again (it starts by itself within a minute while the door is on). Office PCs are not affected.',
    }
  }
  return {
    kind: 'ok',
    label: 'Open',
    text: `Port ${s.guard.listen || '8444'} answers only Orbit's programs: without a PC certificate only Orbit Setup's enrollment, with one only that PC's tunnel. Never the dashboard.`,
  }
}

/** A number of minutes in words: 15 minutes, 1 hour, 6 hours, 1 day, 7 days. */
export function minutesInWords(m: number): string {
  if (m < 60) return `${m} ${m === 1 ? 'minute' : 'minutes'}`
  if (m < 1440) {
    const h = Math.round(m / 60)
    return `${h} ${h === 1 ? 'hour' : 'hours'}`
  }
  const d = Math.round(m / 1440)
  return `${d} ${d === 1 ? 'day' : 'days'}`
}

/** "20 refused attempts in 10 minutes block an address for 15 minutes, then 1 hour, 6 hours, 1 day, 7 days." */
export function blockRuleText(r: DoorStatus['rules']): string {
  const steps = r.block_steps_minutes.map(minutesInWords)
  const first = steps[0] ?? ''
  const rest = steps.slice(1)
  return `${r.block_after} refused attempts in ${r.window_minutes} minutes block an address for ${first}${rest.length ? `, then ${rest.join(', ')} on repeats` : ''}.`
}

/** The device card's headline. */
export const deviceDoorLabel: Record<DeviceDoorState, StatusView> = {
  none: { kind: 'unknown', label: 'Not used' },
  active: { kind: 'ok', label: 'Certificate active' },
  expired: { kind: 'unknown', label: 'Certificate expired' },
  revoked: { kind: 'crit', label: 'Revoked' },
  revoked_auto: { kind: 'unknown', label: 'Certificate ended' },
}

export const certStateLabel: Record<DoorCertState, StatusView> = {
  active: { kind: 'ok', label: 'Active' },
  expired: { kind: 'unknown', label: 'Expired' },
  revoked: { kind: 'crit', label: 'Revoked' },
}

/** One line under the card's headline, in plain words. */
export function deviceDoorText(d: DeviceDoor, hostname: string): string {
  switch (d.state) {
    case 'revoked':
      return `${hostname} can't use the outside door: Orbit refuses its certificates and signs no new one until a super admin allows it again.`
    case 'active':
      return `${hostname} has a door certificate: outside the office it reaches Orbit through the door with it. Revoke cuts it off at once.`
    case 'expired':
      return `${hostname}'s door certificate has expired. The PC asks for a new one by itself when it is outside the office.`
    case 'revoked_auto':
      return `${hostname}'s door certificate ended (replaced, or the PC was retired or got a new identity). It asks for a new one when needed.`
    default:
      return `${hostname} has not used the outside door. Revoke now stops it from ever getting a door certificate (a lost or stolen laptop).`
  }
}

/** The never-block list as typed (commas, spaces or new lines) -> addresses. */
export function parseAddressList(text: string): string[] {
  return text
    .split(/[\s,;]+/)
    .map((s) => s.trim())
    .filter(Boolean)
}

/** A rough check before sending (the server checks for real): an IPv4/IPv6 address or a range like 203.0.113.0/28. */
export function addressError(a: string): string | null {
  const v4 = /^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}(\/([0-9]|[12]\d|3[0-2]))?$/
  const v6 = /^[0-9a-fA-F:]+(\/\d{1,3})?$/
  if (v4.test(a) || (a.includes(':') && v6.test(a))) return null
  return `"${a}" is not an address or a range like 203.0.113.0/28`
}
