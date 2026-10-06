// "Install Orbit by IP": an Orbit PC on the same network (the relay) installs Orbit on other PCs by their IP or
// hostname, with a Windows admin account typed each time (never stored). API: /api/agent-push (backend
// app/routers/agent_push.py). The push is a job on the relay; the per-PC results are in that job's output.
import { apiGet, apiPost } from '@/lib/api'
import type { Job } from '@/lib/jobs'
import type { Ts } from '@/lib/types'

/** At most this many PCs in one push (the backend's MAX_TARGETS). */
export const MAX_TARGETS = 50

/** An Orbit PC that can run the install for other PCs (approved Windows PC with the agent and a remote-control link). */
export interface Relay {
  id: number
  hostname: string
  primary_ip: string | null
  branch_name: string | null
  room_name: string | null
  /** Its remote-control link is connected now (an offline relay can't push). */
  online: boolean
  /** It has an address in the first target's /24. */
  same_subnet: boolean
}

export interface RelayList {
  /** Best first: online and on the same network. */
  items: Relay[]
  /** The relay Orbit recommends; null when none is online. */
  suggested_id: number | null
  as_of: Ts
}

export interface PushInput {
  targets: string[]
  username: string
  password: string
  relay_id?: number
}

/** The relay PCs, sorted for the first target (same network first). */
export const pushRelays = (target?: string) =>
  apiGet<RelayList>('/agent-push/relays', target ? { target } : undefined)

/** Starts the push: a job on the relay ("Confirm it's you" comes up through the shared step-up gate). */
export const pushInstall = (b: PushInput) => apiPost<Job>('/agent-push', b)

/**
 * The PCs typed in the box: split on commas, semicolons, spaces and new lines, trimmed, without empties and
 * without repeats (any case), in the order typed.
 */
export function parseTargets(raw: string): string[] {
  const out: string[] = []
  const seen = new Set<string>()
  for (const part of raw.split(/[\s,;]+/)) {
    const t = part.trim()
    if (!t) continue
    const key = t.toLowerCase()
    if (seen.has(key)) continue
    seen.add(key)
    out.push(t)
  }
  return out
}

const IPV4_PART = /^(0|[1-9]\d{0,2})$/
const HOSTNAME = /^(?=.{1,253}$)([A-Za-z0-9_][A-Za-z0-9_-]{0,62}\.?)+$/

/** An IPv4 or IPv6 address or a hostname (the same rules as the backend; the server checks again). */
export function isTargetLike(value: string): boolean {
  const t = value.trim().replace(/\.+$/, '')
  if (!t || t.length > 253) return false
  const parts = t.split('.')
  if (parts.length === 4 && parts.every((p) => IPV4_PART.test(p) && Number(p) <= 255)) return true
  if (t.includes(':')) return /^[0-9a-f:.]+$/i.test(t) && (t.match(/:/g)?.length ?? 0) >= 2
  return HOSTNAME.test(t) && !/^\d+$/.test(t.replace(/\./g, ''))
}

/** Why the target list can't be sent, in plain English, or null when it is fine. */
export function targetsError(targets: string[]): string | null {
  if (targets.length === 0) return 'Give at least one PC IP or hostname'
  if (targets.length > MAX_TARGETS) return `At most ${MAX_TARGETS} PCs in one push (you gave ${targets.length})`
  const bad = targets.find((t) => !isTargetLike(t))
  return bad ? `Not a valid IP or hostname: ${bad.length > 60 ? `${bad.slice(0, 59)}…` : bad}` : null
}

/** "HO-PC01 (192.168.5.20) · Head office → Dealing room · same network" (and "· offline" when it is off). */
export function relayLabel(r: Relay): string {
  const parts = [`${r.hostname}${r.primary_ip ? ` (${r.primary_ip})` : ''}`]
  if (r.room_name) parts.push(r.branch_name ? `${r.branch_name} → ${r.room_name}` : r.room_name)
  if (r.same_subnet) parts.push('same network')
  if (!r.online) parts.push('offline')
  return parts.join(' · ')
}
