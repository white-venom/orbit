// RDP hosts: the machines people work on over Remote Desktop. Rack RDP servers and shared PCs (Windows Server
// desktops several people use) always count; a PC or server counts while someone from another machine is connected.
// One wording everywhere (Overview, RDP page, device page): "RDP hosts", with the kinds spelled out.
import type { DeviceDetail, DeviceType, RdpServer, RdpSession } from './types'

const HOST_KIND: Partial<Record<DeviceType, [string, string]>> = {
  rdp_server: ['RDP server', 'RDP servers'],
  shared_pc: ['shared PC', 'shared PCs'],
  server: ['server', 'servers'],
  pc: ['PC', 'PCs'],
}
const HOST_ORDER: DeviceType[] = ['rdp_server', 'shared_pc', 'server', 'pc']

export function hostKindLabel(type: DeviceType, n: number): string {
  const names = HOST_KIND[type] ?? [type, type]
  return n === 1 ? names[0] : names[1]
}

/** [{type, count, label}] for the non-zero kinds, RDP servers first. */
export function hostKinds(byType: Partial<Record<DeviceType, number>> | undefined): { type: DeviceType; count: number; label: string }[] {
  if (!byType) return []
  const known = HOST_ORDER.filter((t) => (byType[t] ?? 0) > 0)
  const other = (Object.keys(byType) as DeviceType[]).filter((t) => !HOST_ORDER.includes(t) && (byType[t] ?? 0) > 0)
  return [...known, ...other].map((t) => ({ type: t, count: byType[t] ?? 0, label: hostKindLabel(t, byType[t] ?? 0) }))
}

/** "12 RDP servers Â· 1 shared PC" (empty string when there are none). */
export function hostKindsText(byType: Partial<Record<DeviceType, number>> | undefined): string {
  return hostKinds(byType)
    .map((k) => `${k.count} ${k.label}`)
    .join(' Â· ')
}

/** Counts per type of a list of hosts. */
export function countByType(hosts: { type: DeviceType }[]): Partial<Record<DeviceType, number>> {
  const out: Partial<Record<DeviceType, number>> = {}
  for (const h of hosts) out[h.type] = (out[h.type] ?? 0) + 1
  return out
}

export const NO_RDP_HOSTS =
  'No RDP servers or shared PCs yet. A machine shows here once its Orbit agent reports and it has the type RDP server or Shared PC (Locations â†’ Change type), or while someone works on it over Remote Desktop.'

/** A session with no client PC: someone at the machine itself. Same words as the login history (lib/logons.ts). */
export const AT_THE_MACHINE = 'At the machine'

/**
 * What the "Client PC" of a session (or the "From" of a logged-in user) is when Windows gives no client name: a
 * connected session without one is someone at the machine itself; a disconnected session has lost its client name.
 */
export function noClientText(s: Pick<RdpSession, 'state'> & { ended_at?: string | null }): string {
  if (s.state === 'disconnected' || s.ended_at) return 'â€” (disconnected)'
  return AT_THE_MACHINE
}

/** Where the client PC sits, or why that is not known. */
export function clientPlaceText(s: {
  client_name: string | null
  client_device_id: number | null
  client_branch_name: string | null
  client_room_name: string | null
}): string | null {
  if (s.client_branch_name) return null // shown as "Branch â†’ Room"
  if (s.client_device_id) return 'No room yet'
  if (s.client_name) return 'Not in Orbit'
  return null
}

/**
 * A "PC" that looks like a shared PC: Windows Server on a desktop-type chassis with several people logged in.
 * Returns the reason ("Windows Server, desktop, 3 users"), or null.
 */
export function sharedPcHint(d: Pick<DeviceDetail, 'type' | 'os_name' | 'hardware' | 'users' | 'users_count'>): string | null {
  if (d.type !== 'pc') return null
  if (!/windows server/i.test(d.os_name ?? '')) return null
  const chassis = d.hardware?.chassis ?? ''
  if (!['desktop', 'laptop', 'other'].includes(chassis)) return null
  const users = Math.max(d.users?.length ?? 0, d.users_count ?? 0)
  if (users < 2) return null
  return `Windows Server, ${chassis === 'other' ? 'desktop-type chassis' : chassis}, ${users} users`
}

/** Sessions that run on this machine (it is the RDP host) and those this PC opened on other machines. */
export function splitSessions(deviceId: number, sessions: RdpSession[]): { hosted: RdpSession[]; opened: RdpSession[] } {
  return {
    hosted: sessions.filter((s) => s.server_id === deviceId),
    opened: sessions.filter((s) => s.server_id !== deviceId),
  }
}

export type HostHealth = 'ok' | 'warn' | 'crit'

/** Card colour from the load: offline or CPU / RAM at 90 % or more = red, 70 % or more = amber, else green. */
export function hostHealth(s: Pick<RdpServer, 'online' | 'cpu_pct' | 'ram_pct'>): HostHealth {
  if (s.online === 'offline') return 'crit'
  return loadLevel(Math.max(s.cpu_pct ?? 0, s.ram_pct ?? 0))
}

export function loadLevel(pct: number | null): HostHealth {
  const v = pct ?? 0
  return v >= 90 ? 'crit' : v >= 70 ? 'warn' : 'ok'
}

/** Most sessions first; ties by name. */
export function sortBySessions(list: RdpServer[]): RdpServer[] {
  const n = (s: RdpServer) => s.sessions_active + s.sessions_idle + s.sessions_disconnected
  return [...list].sort((a, b) => n(b) - n(a) || a.hostname.localeCompare(b.hostname))
}

export const NO_BRANCH = 'No branch'

/** Branch groups by name; inside each, the busiest host first. "No branch" last. */
export function groupByBranch(list: RdpServer[]): [string, RdpServer[]][] {
  const groups = new Map<string, RdpServer[]>()
  for (const s of list) {
    const key = s.branch_name || NO_BRANCH
    groups.set(key, [...(groups.get(key) ?? []), s])
  }
  return [...groups.entries()]
    .map(([k, v]) => [k, sortBySessions(v)] as [string, RdpServer[]])
    .sort(([a], [b]) => (a === NO_BRANCH ? 1 : b === NO_BRANCH ? -1 : a.localeCompare(b)))
}
