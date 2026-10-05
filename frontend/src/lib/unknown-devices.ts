// Unknown devices (found by the network scan, no agent) on the Pending page.
import type { DeviceType } from './types'

/** What the scan's open ports suggest (backend discovery.guess_kind). */
export const KIND_LABEL: Record<string, string> = {
  printer: 'Printer',
  windows: 'Windows device',
  camera: 'Camera / DVR',
  network_device: 'Network device',
  linux: 'Linux / SSH device',
  web_device: 'Web device',
  unknown: 'Unknown',
}

/** Types an agentless device can be approved as, most likely first. */
export const UNKNOWN_APPROVE_TYPES: DeviceType[] = ['printer', 'switch', 'firewall', 'server', 'pc', 'other']

/** The type the Approve dialog starts on, from what the scan saw. */
export function typeForKind(kind: string | null | undefined): DeviceType {
  if (kind === 'printer') return 'printer'
  if (kind === 'network_device') return 'switch'
  if (kind === 'windows') return 'pc'
  return 'other'
}

/**
 * True when the last scan still found the device only as an old entry in a PC's network list: the PCs keep such
 * entries for days, while "Last seen" moves only when a PC confirms the device answered. Then the table says so
 * next to "Last seen", which otherwise looks stuck at 2-3 days although the scan ran minutes ago (QA 2026-10-04).
 */
export function onlyListedSince(d: { last_seen_at: string | null; discovery_listed_at?: string | null }): boolean {
  if (!d.discovery_listed_at) return false
  const listed = Date.parse(d.discovery_listed_at)
  if (Number.isNaN(listed)) return false
  const seen = d.last_seen_at ? Date.parse(d.last_seen_at) : NaN
  return Number.isNaN(seen) || listed - seen > 60 * 60_000
}

/** The name to show: the DNS / NetBIOS name when the scan found one, else the IP. */
export function unknownDisplayName(d: { hostname: string; primary_ip: string | null }): string {
  return d.hostname && d.hostname !== d.primary_ip ? d.hostname : (d.primary_ip ?? d.hostname)
}
