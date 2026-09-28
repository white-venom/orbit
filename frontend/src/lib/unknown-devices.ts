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

/** The name to show: the DNS / NetBIOS name when the scan found one, else the IP. */
export function unknownDisplayName(d: { hostname: string; primary_ip: string | null }): string {
  return d.hostname && d.hostname !== d.primary_ip ? d.hostname : (d.primary_ip ?? d.hostname)
}
