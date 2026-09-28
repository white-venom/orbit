// Agent updates (super admin only): types for /api/agent-updates and pure helpers for the page.
import type { StatusView } from './status'

export type AgentDeviceState =
  | 'identity_mismatch'
  | 'rejected'
  | 'failed'
  | 'updating'
  | 'pending'
  | 'paused'
  | 'updated'
  | 'no_rollout'
  | 'not_checking_in'

export type RolloutTarget = 'devices' | 'branches' | 'rooms' | 'all'
export type RolloutKind = 'update' | 'rollback'

export interface AgentVersion {
  id: number
  version: string
  built_at: string | null
  published_at: string
  published_by: string
  notes: string
  file_count: number
  package_size: number
  package_sha256: string
  key_id: string
  min_installer_version: string
  source_commit: string | null
  demo: boolean
  files_present: boolean
  rollback_available: boolean
  rollback_expires_at: string | null
  devices_on: number
}

export interface AgentRollout {
  id: number
  version: string
  kind: RolloutKind
  target: RolloutTarget
  target_ids: number[]
  target_labels: string[]
  percent: number
  paused: boolean
  created_at: string
  created_by: string
  updated_at: string
  devices_governed: number
  devices_updated: number
  devices_failed: number
}

export interface AgentDevice {
  device_id: number
  hostname: string
  type: string
  branch_id: number | null
  branch_name: string | null
  room_id: number | null
  room_name: string | null
  current_version: string | null
  target_version: string | null
  state: AgentDeviceState
  error: string | null
  rollout_id: number | null
  last_check_at: string | null
  last_report_at: string | null
}

export interface AgentUpdatesPage {
  as_of: string
  latest_version: string | null
  versions: AgentVersion[]
  rollouts: AgentRollout[]
  devices: AgentDevice[]
  totals: {
    devices: number
    updated: number
    pending: number
    failed: number
    not_checking_in: number
    no_rollout: number
    /** Left out of `devices`: never reported an Orbit agent version and never checked in (older backends: missing). */
    no_agent_version?: number
  }
}

export interface AgentRolloutInput {
  version: string
  kind: RolloutKind
  target: RolloutTarget
  target_ids: number[]
  percent: number
}

export const agentStateStatus: Record<AgentDeviceState, StatusView & { help: string }> = {
  updated: { kind: 'ok', label: 'Up to date', help: 'Runs the version its rollout asks for.' },
  pending: { kind: 'warn', label: 'Waiting', help: 'Gets the update at its next check (every 15 minutes, or after a restart).' },
  updating: { kind: 'info', label: 'Installing', help: 'The PC verified the package and is installing it now.' },
  paused: { kind: 'unknown', label: 'Paused', help: 'Its rollout is paused. The PC keeps its current version.' },
  failed: {
    kind: 'crit',
    label: 'Failed',
    help: 'The install did not finish. The PC kept its old version and tries again later (15 minutes, then longer).',
  },
  rejected: {
    kind: 'crit',
    label: 'Rejected',
    help: 'The PC refused the package because a signature or file check failed. Nothing was installed.',
  },
  identity_mismatch: {
    kind: 'crit',
    label: 'Identity mismatch',
    help: 'Another update identity was used for this PC, for example after a reinstall. Reset it only if you expect that.',
  },
  no_rollout: { kind: 'unknown', label: 'No update planned', help: 'No rollout includes this device.' },
  not_checking_in: {
    kind: 'unknown',
    label: 'Not checking in',
    help: 'No updater has contacted Orbit: the agent is older than 0.2.0 (install it once more) or the PC is off.',
  },
}

export const STATE_ORDER: AgentDeviceState[] = [
  'identity_mismatch',
  'rejected',
  'failed',
  'updating',
  'pending',
  'paused',
  'updated',
  'no_rollout',
  'not_checking_in',
]

/** The first agent version with the updater (older agents never check in). */
export const FIRST_UPDATER_VERSION = '0.2.0'

/**
 * Why a device is "Not checking in", in one short line. Agents older than 0.2.0 have no updater at all, so they
 * can only be fixed by installing the current agent once more.
 */
export function notCheckingInHint(d: Pick<AgentDevice, 'state' | 'current_version'>): string | null {
  if (d.state !== 'not_checking_in') return null
  if (d.current_version && /^\d+\.\d+\.\d+$/.test(d.current_version) && compareVersions(d.current_version, FIRST_UPDATER_VERSION) < 0)
    return `Agent ${d.current_version} has no updater — reinstall with the current installer`
  return 'The updater has not contacted Orbit yet: the PC may be off, or its updater task is not running'
}

/** "Head Office → Accounts", "Head Office", or "No room". */
export function locationLabel(d: Pick<AgentDevice, 'branch_name' | 'room_name'>): string {
  return [d.branch_name, d.room_name].filter(Boolean).join(' → ') || 'No room'
}

/** -1 / 0 / 1 like a <=> b for "1.2.3" versions. */
export function compareVersions(a: string, b: string): number {
  const pa = a.split('.').map(Number)
  const pb = b.split('.').map(Number)
  for (let i = 0; i < 3; i++) {
    const d = (pa[i] ?? 0) - (pb[i] ?? 0)
    if (d !== 0) return d > 0 ? 1 : -1
  }
  return 0
}

export const targetLabel: Record<RolloutTarget, string> = {
  devices: 'Picked devices',
  branches: 'Branches',
  rooms: 'Rooms',
  all: 'All devices',
}

/** "All devices", "All devices · 25 %", "3 devices", "Branch 1" … for tables and toasts. */
export function targetSummary(r: Pick<AgentRollout, 'target' | 'target_labels' | 'percent'>): string {
  const share = r.target !== 'devices' && r.percent < 100 ? ` · ${r.percent}%` : ''
  if (r.target === 'all') return `All devices${share}`
  const n = r.target_labels.length
  if (r.target === 'devices') return n === 1 ? r.target_labels[0] : `${n} devices`
  const noun = r.target === 'branches' ? ['branch', 'branches'] : ['room', 'rooms']
  return `${n === 1 ? r.target_labels[0] : `${n} ${noun[1]}`}${share}`
}

export function rolloutStatus(r: Pick<AgentRollout, 'paused' | 'devices_governed' | 'devices_updated'>): StatusView {
  if (r.paused) return { kind: 'warn', label: 'Paused' }
  if (r.devices_governed > 0 && r.devices_updated === r.devices_governed) return { kind: 'ok', label: 'Done' }
  return { kind: 'info', label: 'Active' }
}

export function formatSize(bytes: number): string {
  if (bytes >= 1_000_000) return `${(bytes / 1_000_000).toFixed(1)} MB`
  return `${Math.max(1, Math.round(bytes / 1000))} kB`
}

/** Older versions a rollback may go to: they need a valid signed rollback authorization. */
export function canRollBackTo(v: AgentVersion, latest: string | null): boolean {
  return v.rollback_available && latest !== null && compareVersions(v.version, latest) < 0
}

/** Share options for rollouts to branches, rooms or everyone (a phased rollout widens step by step). */
export const PERCENT_OPTIONS = [10, 25, 50, 100]
