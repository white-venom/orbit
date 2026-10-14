// Wake-on-LAN (queue item T10): can Orbit wake a PC again after it was put to sleep, and "Fix wake settings".
// Types and plain-English helpers for the Power menu, the device page's "Wake from sleep" card and the Devices filter
// (docs/api-contract.md "Power", wake readiness). The rules live in the backend (app/wake.py).
import { apiPost } from './api'
import type { PowerJob } from './power'
import type { StatusView } from './status'
import type { Ts } from './types'

export type WakeState = 'yes' | 'no' | 'unknown'
export type WakeCheckState = 'ok' | 'bad' | 'unknown'

export interface WakeCheck {
  /** cable | magic | armed | sleep | hibernate | senders */
  key: string
  label: string
  state: WakeCheckState
  text: string
}

export interface WakeEvent {
  at: Ts
  /** Last sleep: sleep | hibernate | modern_standby. */
  state?: string | null
  /** Last wake: what woke it ("Power Button", the network card…). */
  source?: string | null
}

export interface WakeReadiness {
  state: WakeState
  /** The first problem, or why it should work. */
  reason: string
  /** What to do about it. */
  fix: string | null
  /** "Fix wake settings" can change what is wrong. */
  fixable: boolean
  checks: WakeCheck[]
  notes: string[]
  /** The PC's LAN, e.g. "192.168.5.0/24". */
  network: string | null
  mac: string | null
  /** The wired network card. */
  card: string | null
  /** Other Orbit PCs in that network (they can send the wake-up). */
  senders: number
  senders_online: number
  last_sleep: WakeEvent | null
  last_wake: WakeEvent | null
  hibernate_after_s: number | null
  fast_startup: boolean | null
  as_of: Ts | null
}

export interface FixWakeInput {
  fast_startup_off?: boolean
  hibernate_after_off?: boolean
  /** The card restarts a few seconds after the change: a short network drop. */
  confirm_network_drop: boolean
  /** Someone is signed in (RDP users included): their session drops while the card restarts. */
  confirm_users?: boolean
}

/** Whether "Fix wake settings" may start: the network-drop tick, and the signed-in-users tick when anyone is signed in. */
export function fixWakeReady(o: { confirmDrop: boolean; confirmUsers: boolean; users: string | null | undefined }): boolean {
  return o.confirmDrop && (!o.users || o.confirmUsers)
}

export const wakeApi = {
  fix: (id: number, b: FixWakeInput) => apiPost<PowerJob>(`/devices/${id}/wake-fix`, b),
}

export const wakeStatus: Record<WakeState, StatusView> = {
  yes: { kind: 'ok', label: 'Can be woken' },
  no: { kind: 'crit', label: 'Can’t be woken' },
  unknown: { kind: 'unknown', label: 'Wake not known' },
}

export const wakeCheckStatus: Record<WakeCheckState, StatusView> = {
  ok: { kind: 'ok', label: 'OK' },
  bad: { kind: 'crit', label: 'Problem' },
  unknown: { kind: 'unknown', label: 'Not known' },
}

/** The Devices list filter (GET /devices?wake=). */
export const WAKE_FILTERS: { value: WakeState; label: string }[] = [
  { value: 'yes', label: 'Can be woken' },
  { value: 'no', label: 'Can’t be woken' },
  { value: 'unknown', label: 'Wake not known' },
]

export function readWakeFilter(value: string | null): WakeState | '' {
  return value === 'yes' || value === 'no' || value === 'unknown' ? value : ''
}

/** Who may open "Fix wake settings" for a device: devices.manage and power.control, a Windows PC it controls. */
export function canFixWake(
  d: { state: string; view_only?: boolean; os_family?: string | null },
  can: (p: 'devices.manage' | 'power.control') => boolean,
): boolean {
  return can('devices.manage') && can('power.control') && d.state === 'approved' && !d.view_only && d.os_family !== 'linux'
}

/** A refusal of Sleep because Orbit may not wake the PC again (the server's reason; the user can confirm it). */
export function isWakeRefusal(reason: string | null | undefined): boolean {
  return !!reason && /^Orbit (can't|can’t|may not be able to) wake it again/.test(reason)
}

/** Sleep asks for an extra confirm when Orbit may not be able to wake the PC again. */
export function needsWakeConfirm(r: WakeReadiness | null | undefined): r is WakeReadiness {
  return r != null && r.state !== 'yes'
}

export function sleepWarningTitle(r: WakeReadiness): string {
  return r.state === 'no' ? 'Orbit can’t wake this PC again' : 'Orbit may not be able to wake this PC again'
}

export const SLEEP_CONFIRM_LABEL = 'I understand: someone at the PC must press its power button to wake it'

/** "4 other Orbit PCs in 192.168.5.0/24 can send the wake-up (2 on now)". */
export function sendersText(r: Pick<WakeReadiness, 'senders' | 'senders_online' | 'network'>): string {
  if (!r.network) return 'Orbit doesn’t know this PC’s network yet'
  if (r.senders === 0) return `No other PC with the Orbit agent in ${r.network}`
  const pcs = r.senders === 1 ? '1 other Orbit PC' : `${r.senders} other Orbit PCs`
  return `${pcs} in ${r.network} can send the wake-up (${r.senders_online} on now)`
}

/** Shown before a wake-up when no other Orbit PC on the PC's network is on right now. */
export function noSenderWarning(r: WakeReadiness | null | undefined): string | null {
  if (!r || !r.network || r.senders_online > 0) return null
  return r.senders === 0
    ? `No other PC with the Orbit agent is in its network (${r.network}). The Orbit server can’t reach that network itself, so the wake-up will probably not arrive.`
    : `No other PC with the Orbit agent is on in its network (${r.network}) right now. Orbit still asks MeshCentral, but the wake-up will probably not arrive.`
}

const SLEEP_KIND: Record<string, string> = { sleep: 'sleep', hibernate: 'hibernate', modern_standby: 'Modern Standby' }

export function sleepKindLabel(state: string | null | undefined): string {
  return (state && SLEEP_KIND[state]) || 'sleep'
}

/** "3 hours", "20 minutes"; 0 / null = never. */
export function hibernateAfterLabel(seconds: number | null | undefined): string {
  if (!seconds) return 'Never'
  if (seconds % 3600 === 0) return seconds === 3600 ? '1 hour' : `${seconds / 3600} hours`
  const m = Math.max(1, Math.round(seconds / 60))
  return m === 1 ? '1 minute' : `${m} minutes`
}

/** "Fix wake settings" offers to stop "Hibernate after" only where a hibernate check isn't OK. */
export function offersHibernateFix(r: WakeReadiness | null | undefined): boolean {
  return !!r && r.checks.some((c) => c.key === 'hibernate' && c.state !== 'ok')
}

export const FIX_WAKE_TEXT =
  'Orbit turns on “Wake on Magic Packet” (and its shutdown wake-on-LAN setting) on the PC’s wired network card and “Allow this device to wake the computer”.'
export const NETWORK_DROP_TEXT =
  'The network card restarts about 8 seconds later: the PC is off the network for a few seconds (Remote Desktop users reconnect by themselves).'
