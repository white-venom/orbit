// Windows Update install (Phase 2b): install the pending updates on PCs as a job (kind "windows.update"). Trading PCs
// are refused during market hours unless a super admin forces it; "Restart after install" follows the power rules.
// Types mirror docs/api-contract.md "Windows Update install".
import { apiGet, apiPost } from './api'
import type { Job } from './jobs'
import type { StatusView } from './status'
import type { DeviceType, Ts } from './types'

export type UpdateState = 'up_to_date' | 'pending' | 'overdue' | 'unknown'
export type UpdateScope = 'all' | 'security'

export interface UpdateDevice {
  id: number
  hostname: string
  alias: string | null
  /** The person at the PC (request 103); older backends: missing. */
  user_name?: string | null
  type: DeviceType
  branch_id: number | null
  branch_name: string | null
  room_id: number | null
  room_name: string | null
  /** The agent's last Windows Update scan; null = not reported. */
  pending: number | null
  last_installed_at: Ts | null
  state: UpdateState
  /** Its agent reported a MeshCentral link; nothing runs without it. */
  linked: boolean
  /** MeshCentral agent connected now; null without a link. */
  online: boolean | null
  /** The PC itself by the monitoring (older backends: missing). */
  pc_online?: boolean | null
  /** Has an address on a trading network. */
  trading: boolean
  /** Why the market-hours rule refuses it right now. */
  refusal: string | null
}

export interface UpdatesPage {
  as_of: Ts
  items: UpdateDevice[]
  totals: Record<UpdateState, number>
  market: { open: boolean; segments: string[]; until: string | null }
  guard: boolean
  can_force: boolean
  can_restart: boolean
}

export interface UpdateRunInput {
  device_ids: number[]
  scope: UpdateScope
  restart_after: boolean
  force: boolean
}

export const getWindowsUpdates = () => apiGet<UpdatesPage>('/windows-updates')
export const runWindowsUpdates = (b: UpdateRunInput) => apiPost<Job>('/windows-updates', b)

export const updateStateView: Record<UpdateState, StatusView> = {
  up_to_date: { kind: 'ok', label: 'Up to date' },
  pending: { kind: 'warn', label: 'Pending' },
  overdue: { kind: 'crit', label: 'Overdue' },
  unknown: { kind: 'unknown', label: 'Not reported' },
}

export const SCOPE_LABEL: Record<UpdateScope, string> = {
  all: 'All pending updates',
  security: 'Security, critical and antivirus definition updates only',
}

export interface UpdateFilter {
  branchId: number | null
  roomId: number | null
  search: string
  /** Only PCs with pending updates (pending or overdue). */
  onlyPending: boolean
}

export function filterUpdateDevices(items: UpdateDevice[], f: UpdateFilter): UpdateDevice[] {
  const q = f.search.trim().toLowerCase()
  return items.filter(
    (d) =>
      (!f.onlyPending || d.state === 'pending' || d.state === 'overdue') &&
      (f.branchId === null || d.branch_id === f.branchId) &&
      (f.roomId === null || d.room_id === f.roomId) &&
      (!q || d.hostname.toLowerCase().includes(q) || (d.alias ?? '').toLowerCase().includes(q) || (d.user_name ?? '').toLowerCase().includes(q) || (d.room_name ?? '').toLowerCase().includes(q)),
  )
}

/** "Market open now (MCX until 23:30)", or null when every segment is closed. */
export function marketText(m: UpdatesPage['market']): string | null {
  if (!m.open) return null
  return `Market open now (${m.segments.join(', ')} until ${m.until ?? '?'})`
}

/** The run summary under the options: what will happen, in one line. */
export function runSummary(o: { count: number; scope: UpdateScope; restartAfter: boolean; refused: number; force: boolean }): string {
  if (o.count === 0) return 'Pick the PCs to update.'
  const what = o.scope === 'security' ? 'security updates' : 'all pending updates'
  const pcs = `${o.count} ${o.count === 1 ? 'PC' : 'PCs'}`
  const restart = o.restartAfter ? 'then restart where Windows needs it (with a warning, through the power rules)' : 'no restart'
  let text = `Installs ${what} on ${pcs} as SYSTEM, ${restart}.`
  if (o.refused > 0)
    text += o.force
      ? ` Forced: ${o.refused} trading ${o.refused === 1 ? 'PC' : 'PCs'} update during market hours.`
      : ` ${o.refused} trading ${o.refused === 1 ? 'PC is' : 'PCs are'} refused while the market is open.`
  return text
}
