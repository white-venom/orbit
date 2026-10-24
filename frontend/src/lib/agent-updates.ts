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
export type AgentPlatform = 'windows' | 'linux'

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
  /** Which devices run this version. Older backends: missing = Windows. */
  platform?: AgentPlatform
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
  /** Of devices_governed: PCs still waiting in Pending (updated too, but not in the device list). Older backends: missing. */
  devices_pending?: number
  /** The platform of the rollout's version; it only reaches devices of that platform. Older backends: missing = Windows. */
  platform?: AgentPlatform
  /** finished: every device it decides for runs its version; superseded: newer rollouts decide for all its devices.
   *  Neither has anything to pause. Older backends: missing. */
  state?: RolloutState
  /** Made by Automatic updates: paused, resumed and widened there, not row by row (older backends: missing). */
  automatic?: boolean
}

export type RolloutState = 'active' | 'paused' | 'finished' | 'superseded'

export interface AgentDevice {
  device_id: number
  hostname: string
  /** The person at the PC (request 103); older backends: missing. */
  user_name?: string | null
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
  /** A waiting trading PC while the market is open: why it doesn't update yet. */
  hold?: string | null
}

// ---- Automatic updates (backend app/agent_auto.py) ----

export type AutoStageKey = 'pilot' | 'quarter' | 'all'
export type AutoRunStatus = 'running' | 'paused' | 'done' | 'stopped' | 'replaced'

export interface AutoSettings {
  enabled: boolean
  /** [] = the devices in rooms named "Lab" or "Test". */
  pilot_device_ids: number[]
  soak_hours: number
  min_successes: number
  max_failures: number
  /** Trading PCs update only outside market hours (every rollout). */
  market_hours_guard: boolean
}

export interface AutoStage {
  key: AutoStageKey
  label: string
  state: 'done' | 'current' | 'next' | 'skipped'
  devices: number | null
  updated: number | null
}

export interface AutoRun {
  id: number
  version: string
  stage: AutoStageKey
  status: AutoRunStatus
  started_at: string
  stage_started_at: string
  finished_at: string | null
  paused_at: string | null
  paused_by: string | null
  pause_reason: string | null
  /** In words: what the run waits for, or why it paused. */
  why: string
  /** When the soak time of the current stage ends. */
  next_step_at: string | null
  stages: AutoStage[]
  devices: number
  updated: number
  /** Of `devices`: PCs still waiting in Pending. Missing from older backends. */
  pending?: number
  failed: string[]
  accepted_failures: number
  history: { at: string; text: string }[]
  /** Request 142: failures the PC itself caused (antivirus, full disk, cut-off install); they never pause the run.
   *  Missing from older backends. */
  needs_look?: { hostname: string; reason: string }[]
  /** Pilot stage only: "Pilot: 1 updated, 4 off (skipped), 1 needs a look: ..." */
  pilot_summary?: string | null
}

export interface AutoPlatform {
  platform: AgentPlatform
  target_version: string | null
  target_why: string
  pilots: string[]
  pilot_source: 'picked' | 'lab' | 'auto' | 'none'
  run: AutoRun | null
}

export interface AutoUpdates {
  as_of: string
  settings: AutoSettings
  platforms: AutoPlatform[]
}

export const SOAK_HOUR_OPTIONS = [4, 12, 24, 48, 72, 168]
export const AUTO_LIMITS = { soak: [1, 336], successes: [1, 50], failures: [1, 50], pilots: 50 } as const

const RUN_STATUS: Record<AutoRunStatus, StatusView> = {
  running: { kind: 'info', label: 'Rolling out' },
  paused: { kind: 'warn', label: 'Paused' },
  done: { kind: 'ok', label: 'Done' },
  stopped: { kind: 'unknown', label: 'Stopped' },
  replaced: { kind: 'unknown', label: 'Replaced' },
}

/** The name the backend writes for what Automatic updates did (rollouts, the audit log, a pause). */
export const AUTO_USER = 'Automatic updates'

/** The run's badge; a run that paused itself says so. */
export function autoRunStatus(run: Pick<AutoRun, 'status' | 'paused_by'>): StatusView {
  if (run.status === 'paused' && run.paused_by === AUTO_USER) return { kind: 'crit', label: 'Paused itself' }
  return RUN_STATUS[run.status]
}

/** "Pilot devices (2 of 3 updated)" for the current stage; just the label for the others. */
export function stageText(s: AutoStage): string {
  if (s.state === 'skipped') return `${s.label}: skipped (no pilot devices)`
  if (s.state === 'current' && s.devices !== null && s.updated !== null) return `${s.label}: ${s.updated} of ${s.devices} updated`
  return s.label
}

/** "24 hours", "2 days", "1 week". */
export function hoursLabel(h: number): string {
  if (h % 168 === 0) return h === 168 ? '1 week' : `${h / 168} weeks`
  if (h % 24 === 0) return h === 24 ? '1 day' : `${h / 24} days`
  return h === 1 ? '1 hour' : `${h} hours`
}

/** Where the pilot devices of a new run come from, in one line. */
export function pilotText(p: Pick<AutoPlatform, 'pilots' | 'pilot_source'>): string {
  if (p.pilot_source === 'none') return 'No pilot devices: a new version starts at 25 % of devices. Pick some, or name a room "Lab".'
  const n = p.pilots.length
  const who = n <= 3 ? p.pilots.join(', ') : `${p.pilots.slice(0, 3).join(', ')} and ${n - 3} more`
  return `${n} pilot ${n === 1 ? 'device' : 'devices'} (${p.pilot_source === 'picked' ? 'picked' : p.pilot_source === 'lab' ? 'in the Lab/Test rooms' : 'online PCs that are not trading PCs, as no Lab room exists'}): ${who}`
}

/** Pause / Resume / Next stage now, per run status. */
export function autoActions(run: Pick<AutoRun, 'status' | 'stage'> | null): { pause: boolean; resume: boolean; advance: boolean } {
  if (!run) return { pause: false, resume: false, advance: false }
  return {
    pause: run.status === 'running',
    resume: run.status === 'paused',
    advance: run.status === 'running' && run.stage !== 'all',
  }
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
  /** Devices with the Orbit Linux agent, listed apart: their own version line, never in a Windows rollout. */
  linux_devices?: LinuxAgentDevice[]
  /** The newest Linux installer on the server (null: none uploaded). */
  linux_installer_version?: string | null
  /** The newest published Linux agent version (null / missing: no Linux release published). */
  latest_linux_version?: string | null
  /** Automatic updates (older backends: missing). */
  automatic?: AutoUpdates | null
}

export interface LinuxAgentDevice {
  device_id: number
  hostname: string
  /** The person at the PC (request 103); older backends: missing. */
  user_name?: string | null
  type: string
  branch_name: string | null
  room_name: string | null
  current_version: string | null
  /** The newest Linux installer on the server is newer than this device's agent (null: not known). */
  newer_installer: boolean | null
  last_seen_at: string | null
  /** With the updater on the device: the same update state as a Windows PC. */
  state?: AgentDeviceState
  target_version?: string | null
  error?: string | null
}

/** One line for a Linux device's agent: its version and how it gets updated. */
export function linuxAgentNote(
  d: Pick<LinuxAgentDevice, 'newer_installer' | 'state' | 'target_version'>,
  installer: string | null | undefined,
  hasLinuxRelease = false,
): string {
  // A Linux release exists and the device's updater reports: it is updated by rollouts like a Windows PC.
  if (hasLinuxRelease && d.state && d.state !== 'not_checking_in') {
    const s = agentStateStatus[d.state]
    return d.target_version && d.state !== 'updated' ? `${s.label}: ${d.target_version}. ${s.help}` : `${s.label}. ${s.help}`
  }
  if (hasLinuxRelease)
    return "A Linux release is published: roll it out once this device's updater checks in, or run a newer install-orbit-linux.sh on it"
  if (d.newer_installer && installer)
    return `Linux installer ${installer} is on the server: run install-orbit-linux.sh from it on this device to update`
  return 'Updated by the Linux installer (run a newer install-orbit-linux.sh on the device)'
}

export interface AgentRolloutInput {
  version: string
  /** The version's platform (the server picks the right one when two platforms share a number). */
  platform?: AgentPlatform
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

/** Runs an older version than the newest published Windows release (an unknown version or release: not outdated). */
export function isOutdatedDevice(d: Pick<AgentDevice, 'current_version'>, latest: string | null): boolean {
  return !!latest && !!d.current_version && /^\d+\.\d+\.\d+$/.test(d.current_version) && compareVersions(d.current_version, latest) < 0
}

/** Sort choices of the Devices table. "Outdated first" is the oldest version first: every outdated PC is older than the newest. */
export type DeviceSortMode = 'status' | 'outdated' | 'version_desc' | 'version_asc'
export const DEVICE_SORT_OPTIONS: { value: DeviceSortMode; label: string; sort: { key: string; dir: 'asc' | 'desc' } }[] = [
  { value: 'status', label: 'Sort: status', sort: { key: 'state', dir: 'asc' } },
  { value: 'outdated', label: 'Sort: outdated first', sort: { key: 'current', dir: 'asc' } },
  { value: 'version_desc', label: 'Sort: newest PC Helper first', sort: { key: 'current', dir: 'desc' } },
  { value: 'version_asc', label: 'Sort: oldest PC Helper first', sort: { key: 'current', dir: 'asc' } },
]

/** The PC Helper version as a sort key that orders numerically (0.10.0 after 0.9.0); unknown versions sort as null. */
export function helperVersionSortKey(v: string | null): string | null {
  return v && /^\d+\.\d+\.\d+$/.test(v) ? v.split('.').map((n) => n.padStart(6, '0')).join('.') : null
}

export const platformLabel: Record<AgentPlatform, string> ={ windows: 'Windows', linux: 'Linux' }

/** The platform of a version, rollout or release row (older backends send none: Windows). */
export function platformOf(x: { platform?: AgentPlatform | null }): AgentPlatform {
  return x.platform === 'linux' ? 'linux' : 'windows'
}

/** The newest published version of one platform. */
export function latestFor(page: Pick<AgentUpdatesPage, 'latest_version' | 'latest_linux_version'>, platform: AgentPlatform): string | null {
  return (platform === 'linux' ? page.latest_linux_version : page.latest_version) ?? null
}

/** "All Windows PCs" / "All Linux PCs". */
export function allTargetLabel(platform: AgentPlatform | undefined | null): string {
  return `All ${platformLabel[platform === 'linux' ? 'linux' : 'windows']} PCs`
}

export interface PickableDevice {
  device_id: number
  hostname: string
  user_name?: string | null
  branch_name: string | null
  room_name: string | null
}

/** Only devices of the version's platform can be picked in a rollout. */
export function pickableDevices(page: Pick<AgentUpdatesPage, 'devices' | 'linux_devices'>, platform: AgentPlatform): PickableDevice[] {
  return platform === 'linux' ? (page.linux_devices ?? []) : page.devices
}

// ---- Staged rollouts (request 118): 2 test PCs → one room → all, the admin starts each stage ----

export type RolloutStage = 1 | 2 | 3
export const STAGE_LABELS: Record<RolloutStage, string> = {
  1: '1. Two test PCs',
  2: '2. One room',
  3: '3. All devices',
}

/** The stage a version has reached, from its earlier manual rollouts (automatic ones don't count): none → 1, only
 *  picked devices → 2, a room or branch → 3. */
export function nextStage(rollouts: Pick<AgentRollout, 'version' | 'kind' | 'target' | 'platform' | 'automatic'>[], version: string, platform: AgentPlatform): RolloutStage {
  const mine = rollouts.filter((r) => r.version === version && r.kind === 'update' && !r.automatic && (r.platform ?? 'windows') === platform)
  if (mine.some((r) => r.target === 'rooms' || r.target === 'branches' || r.target === 'all')) return 3
  return mine.some((r) => r.target === 'devices') ? 2 : 1
}

/** Step B: what the "Next stage" button on a manual update rollout offers (null: none, e.g. it went to all devices).
 *  ready: every device it decides for runs the version and none failed, so the admin can OK the next stage. */
export function nextStageOffer(
  r: Pick<AgentRollout, 'kind' | 'target' | 'automatic' | 'devices_governed' | 'devices_updated' | 'devices_failed'>,
): { label: string; ready: boolean; why: string } | null {
  if (r.kind !== 'update' || r.automatic || r.target === 'all') return null
  const label = r.target === 'devices' ? 'Next: one room' : 'Next: all devices'
  if (r.devices_failed > 0) return { label, ready: false, why: `${r.devices_failed} failed: look at them first` }
  if (r.devices_governed === 0 || r.devices_updated < r.devices_governed) {
    return { label, ready: false, why: `Waiting: ${r.devices_updated} of ${r.devices_governed} updated` }
  }
  return { label, ready: true, why: `All ${r.devices_updated} updated, none failed` }
}

/** The newest manual update rollout of each version and platform: only that row offers the next stage. */
export function newestManualIds(rollouts: Pick<AgentRollout, 'id' | 'version' | 'kind' | 'automatic' | 'platform' | 'created_at'>[]): Set<number> {
  const best = new Map<string, Pick<AgentRollout, 'id' | 'created_at'>>()
  for (const r of rollouts) {
    if (r.kind !== 'update' || r.automatic) continue
    const key = `${r.platform ?? 'windows'}|${r.version}`
    const cur = best.get(key)
    if (!cur || r.created_at > cur.created_at || (r.created_at === cur.created_at && r.id > cur.id)) best.set(key, r)
  }
  return new Set([...best.values()].map((r) => r.id))
}

const TEST_ROOM = /\b(lab|test)/i

/** Stage 1: two PCs to try a version on first. PCs in a lab or test room, else the first two by name. */
export function suggestTestPcs(devices: PickableDevice[], n = 2): number[] {
  const byName = devices.slice().sort((a, b) => a.hostname.localeCompare(b.hostname))
  const lab = byName.filter((d) => TEST_ROOM.test(d.room_name ?? ''))
  return [...lab, ...byName.filter((d) => !lab.includes(d))].slice(0, n).map((d) => d.device_id)
}

export const targetLabel: Record<RolloutTarget, string> = {
  devices: 'Picked devices',
  branches: 'Branches',
  rooms: 'Rooms',
  all: 'All devices',
}

/** "All devices", "All devices · 25 %", "3 devices", "Branch 1" … for tables and toasts. */
export function targetSummary(r: Pick<AgentRollout, 'target' | 'target_labels' | 'percent' | 'platform'>): string {
  const share = r.target !== 'devices' && r.percent < 100 ? ` · ${r.percent}%` : ''
  if (r.target === 'all') return `${r.platform === 'linux' ? allTargetLabel('linux') : 'All devices'}${share}`
  const n = r.target_labels.length
  if (r.target === 'devices') return n === 1 ? r.target_labels[0] : `${n} devices`
  const noun = r.target === 'branches' ? ['branch', 'branches'] : ['room', 'rooms']
  return `${n === 1 ? r.target_labels[0] : `${n} ${noun[1]}`}${share}`
}

/** The rollout's state: the server's when it sends one, else worked out the old way (no "superseded" then). */
export function rolloutState(r: Pick<AgentRollout, 'paused' | 'devices_governed' | 'devices_updated' | 'state'>): RolloutState {
  if (r.state) return r.state
  if (r.paused) return 'paused'
  if (r.devices_governed > 0 && r.devices_updated === r.devices_governed) return 'finished'
  return 'active'
}

const ROLLOUT_STATUS: Record<RolloutState, StatusView & { help: string }> = {
  active: { kind: 'info', label: 'Active', help: 'PCs in its target get this version at their next check.' },
  paused: { kind: 'warn', label: 'Paused', help: 'No new installs; PCs keep what they have until it is resumed.' },
  finished: { kind: 'ok', label: 'Finished', help: 'Every PC it decides for runs this version.' },
  superseded: {
    kind: 'unknown',
    label: 'Superseded',
    help: 'A newer rollout includes all of its PCs, so that one decides their version. Nothing is left to pause.',
  },
}

export function rolloutStatus(r: Pick<AgentRollout, 'paused' | 'devices_governed' | 'devices_updated' | 'state'>): StatusView & { help: string } {
  return ROLLOUT_STATUS[rolloutState(r)]
}

/** Pause / Resume only where it changes something: not on a finished or superseded rollout. */
export function canPauseRollout(r: Pick<AgentRollout, 'paused' | 'devices_governed' | 'devices_updated' | 'state'>): boolean {
  const s = rolloutState(r)
  return s === 'active' || s === 'paused'
}

export function formatSize(bytes: number): string {
  if (bytes >= 1_000_000) return `${(bytes / 1_000_000).toFixed(1)} MB`
  return `${Math.max(1, Math.round(bytes / 1000))} kB`
}

/** Older versions a rollback may go to: they need a valid signed rollback authorization. */
export function canRollBackTo(v: AgentVersion, latest: string | null, latestLinux: string | null = null): boolean {
  // Per platform: a Linux version is compared with the newest Linux version, never with the Windows one.
  const newest = platformOf(v) === 'linux' ? latestLinux : latest
  return v.rollback_available && newest !== null && compareVersions(v.version, newest) < 0
}

/** Share options for rollouts to branches, rooms or everyone (a phased rollout widens step by step). */
export const PERCENT_OPTIONS = [10, 25, 50, 100]
