// Control jobs (Phase 2): every control action (restart, script, install, screenshot, ...) is a job with one
// target per device. Types mirror docs/api-contract.md "Phase 2 control"; the API calls live here, not in api.ts.
import { apiGet, apiPost } from './api'
import type { StatusView } from './status'
import type { DeviceType, Ts } from './types'

export type JobKind =
  | 'power.restart'
  | 'power.shutdown'
  | 'power.sleep'
  | 'power.wake'
  | 'power.cancel'
  | 'power.fix_wake'
  | 'script.run'
  | 'software.install'
  | 'screenshot'
  | 'message'
  | 'windows.update'
export type JobStatus = 'queued' | 'running' | 'done' | 'cancelled'
export type TargetStatus = 'queued' | 'waiting' | 'running' | 'ok' | 'failed' | 'refused' | 'skipped' | 'cancelled' | 'expired'

export type JobCounts = Record<TargetStatus, number> & { total: number }

export interface Job {
  id: number
  /** A known kind, or a newer one this page doesn't know yet (shown with a generic label). */
  kind: JobKind | (string & {})
  title: string
  status: JobStatus
  forced: boolean
  created_by: string
  created_at: Ts
  started_at: Ts | null
  finished_at: Ts | null
  expires_at: Ts | null
  schedule_id: number | null
  /** Kind-specific. The job list leaves out a script's body; the job page has it. */
  params: Record<string, unknown>
  /** Only the devices the user can see. */
  counts: JobCounts
  /** "A, B, C and 4 more" */
  devices_label: string
}

export interface JobTarget {
  id: number
  device_id: number
  hostname: string
  /** The person at the PC (request 103); older backends: missing. */
  user_name?: string | null
  device_type: DeviceType
  branch_name: string | null
  room_name: string | null
  status: TargetStatus
  reason: string | null
  output: string | null
  /** The job page gets the first 4,000 characters; getJobTarget() has all of it. */
  output_clipped: boolean
  exit_code: number | null
  attempts: number
  started_at: Ts | null
  finished_at: Ts | null
}

export interface JobDetail extends Job {
  targets: JobTarget[]
  can_cancel: boolean
  can_retry: boolean
}

export type ControlRight =
  | 'power.control'
  | 'power.schedule'
  | 'scripts.run'
  | 'software.install'
  | 'remote.screenshot'
  | 'messages.send'
  | 'updates.install'

/** A device a user may control, for the device picker. */
export interface ControlDevice {
  id: number
  hostname: string
  type: DeviceType
  branch_id: number | null
  branch_name: string | null
  room_id: number | null
  room_name: string | null
  /** Its Orbit agent reported a MeshCentral link; without it nothing can run there. */
  linked: boolean
  /** MeshCentral agent connected now; null without a link. */
  online: boolean | null
  /** The PC itself by the monitoring: on / off / not known (older backends: missing). */
  pc_online?: boolean | null
  power_protect: boolean
  /** windows | linux (null: not known yet). Scripts: bash runs on Linux, PowerShell / cmd on Windows. */
  os_family?: 'windows' | 'linux' | null
  /** The person set in the PC's details (request 103); shown under the PC name and found by the picker's search. */
  user_name?: string | null
}

export interface JobQuery {
  kind?: string
  status?: JobStatus | 'open'
  device_id?: number
  created_by?: 'me'
  limit?: number
  offset?: number
}

export const listJobs = (q: JobQuery = {}) =>
  apiGet<{ items: Job[]; total: number; as_of: Ts }>('/jobs', q as Record<string, string | number | undefined>)
export const getJob = (id: number) => apiGet<JobDetail>(`/jobs/${id}`)
export const getJobTarget = (jobId: number, targetId: number) => apiGet<JobTarget>(`/jobs/${jobId}/targets/${targetId}`)
export const cancelJob = (id: number) => apiPost<JobDetail>(`/jobs/${id}/cancel`)
export const retryJob = (id: number, which: 'failed' | 'expired') => apiPost<Job>(`/jobs/${id}/retry`, { which })
export const controlDevices = (right: ControlRight) =>
  apiGet<{ items: ControlDevice[]; total: number; as_of: Ts }>('/control/devices', { right })

export const jobPath = (id: number) => `/control/jobs/${id}`

/** Device picker: the devices that match the filters (the name search also matches the room, any case). */
export function filterDevices(
  devices: ControlDevice[],
  f: { branchId: number | null; roomId: number | null; type: DeviceType | ''; search: string },
): ControlDevice[] {
  const q = f.search.trim().toLowerCase()
  return devices.filter(
    (d) =>
      (f.branchId === null || d.branch_id === f.branchId) &&
      (f.roomId === null || d.room_id === f.roomId) &&
      (f.type === '' || d.type === f.type) &&
      (!q ||
        d.hostname.toLowerCase().includes(q) ||
        (d.room_name ?? '').toLowerCase().includes(q) ||
        (d.user_name ?? '').toLowerCase().includes(q)),
  )
}

/** The devices a script can run on: bash on Linux devices only, PowerShell / cmd on the others (Windows, or OS not
 * known yet). `os` undefined = every device (power, and the Windows-only rights the backend already filters). */
export function devicesForOs(devices: ControlDevice[], os: 'windows' | 'linux' | undefined): ControlDevice[] {
  if (!os) return devices
  return devices.filter((d) => (d.os_family === 'linux') === (os === 'linux'))
}

/**
 * A picked device's state in the pickers (Run on…, Messages, Windows updates). Jobs run through the remote-control
 * link (MeshCentral), so "offline" there says which one is off: the link while the PC is on (the device page shows it
 * online), or the PC itself (QA 2026-10-04: a bare "Offline" disagreed with the device page).
 */
export function linkStateText(
  d: Pick<ControlDevice, 'linked' | 'online' | 'pc_online'>,
  whenBack = 'runs when it comes back',
): string {
  if (!d.linked) return 'No remote-control link yet'
  if (d.online) return 'Online'
  if (d.pc_online === true) return `Remote-control link offline (the PC is on): ${whenBack}`
  if (d.pc_online === false) return `PC offline: ${whenBack}`
  return `Remote-control link offline: ${whenBack}`
}

// ---- labels ----------------------------------------------------------------------------------------------------

const KIND_LABEL: Record<string, string> = {
  'power.restart': 'Restart',
  'power.shutdown': 'Shut down',
  'power.sleep': 'Sleep',
  'power.wake': 'Wake-on-LAN',
  'power.cancel': 'Cancel shutdown',
  'power.fix_wake': 'Fix wake settings',
  'script.run': 'Script run',
  'software.install': 'Software install',
  screenshot: 'Screenshot',
  message: 'Message',
  'windows.update': 'Windows updates',
  'policy.apply': 'Apply restrictions',
  'agent.push_install': 'Install Orbit by IP',
}

/** "power.restart" → "Restart"; an unknown kind → "Power: something new". */
export function jobKindLabel(kind: string): string {
  const known = KIND_LABEL[kind]
  if (known) return known
  const [area, ...rest] = kind.split('.')
  const head = area.charAt(0).toUpperCase() + area.slice(1).replace(/_/g, ' ')
  const what = rest.join(' ').replace(/_/g, ' ')
  return what ? `${head}: ${what}` : head
}

/** The kind filter on the Jobs page ("" = all kinds). "power" matches every power.* kind. */
export const KIND_FILTERS: { value: string; label: string }[] = [
  { value: '', label: 'All kinds' },
  { value: 'power', label: 'Power' },
  { value: 'script.run', label: 'Script runs' },
  { value: 'software.install', label: 'Software installs' },
  { value: 'screenshot', label: 'Screenshots' },
  { value: 'message', label: 'Messages' },
  { value: 'windows.update', label: 'Windows updates' },
  { value: 'policy.apply', label: 'Restrictions' },
  { value: 'agent.push_install', label: 'Install Orbit by IP' },
]

export const targetStatus: Record<TargetStatus, StatusView & { help: string }> = {
  queued: { kind: 'unknown', label: 'Queued', help: 'Not started yet.' },
  waiting: { kind: 'warn', label: 'Waiting for PC', help: 'The PC is off or its agent is not connected. It runs when the PC comes back.' },
  running: { kind: 'info', label: 'Running', help: 'Running on the PC now.' },
  ok: { kind: 'ok', label: 'Done', help: 'Finished without an error.' },
  failed: { kind: 'crit', label: 'Failed', help: 'It ran and failed, or could not run. See the reason and the output.' },
  refused: { kind: 'warn', label: 'Refused', help: 'A safety rule said no for this device (see the reason).' },
  skipped: { kind: 'unknown', label: 'Skipped', help: 'Nothing to do on this device (see the reason).' },
  cancelled: { kind: 'unknown', label: 'Cancelled', help: 'Cancelled before it started.' },
  expired: { kind: 'crit', label: 'Expired', help: 'The PC did not come online before the job ended.' },
}

const openCount = (c: JobCounts) => c.queued + c.waiting + c.running

/**
 * Still something to come for the devices this user sees: the job is open and one of its devices is queued, waiting
 * or running. (A job counts only the devices the user sees, so its page stops refreshing once they are all done.)
 */
export function isJobOpen(j: Pick<Job, 'status' | 'counts'>): boolean {
  return (j.status === 'queued' || j.status === 'running') && openCount(j.counts) > 0
}

/** The job's status in words: open jobs say so; finished ones say whether everything went well. */
export function jobStatusView(j: Pick<Job, 'status' | 'counts'>): StatusView {
  const c = j.counts
  if (j.status === 'cancelled') return { kind: 'unknown', label: 'Cancelled' }
  if (isJobOpen(j)) {
    if (c.running === 0 && c.queued === 0) return { kind: 'warn', label: 'Waiting for PCs' }
    return j.status === 'queued' && c.running === 0 ? { kind: 'unknown', label: 'Queued' } : { kind: 'info', label: 'Running' }
  }
  const bad = c.failed + c.expired
  if (c.total > 0 && bad === c.total) return { kind: 'crit', label: 'Failed' }
  if (bad > 0) return { kind: 'warn', label: 'Done with problems' }
  if (c.total > 0 && c.refused === c.total) return { kind: 'warn', label: 'Refused' }
  return { kind: 'ok', label: 'Done' }
}

export interface ProgressPart {
  key: 'ok' | 'problem' | 'other' | 'waiting' | 'open'
  count: number
  /** Share of the bar, 0..100. */
  pct: number
  label: string
  /** Design-token class for the bar segment. */
  className: string
}

/** The progress bar of a job: done, failed + expired, refused / skipped / cancelled, waiting, running + queued. */
export function progressParts(c: JobCounts): ProgressPart[] {
  const total = c.total || 0
  const parts: Omit<ProgressPart, 'pct'>[] = [
    { key: 'ok', count: c.ok, label: 'done', className: 'bg-ok-dot' },
    { key: 'problem', count: c.failed + c.expired, label: c.expired && !c.failed ? 'expired' : 'failed', className: 'bg-crit-dot' },
    { key: 'other', count: c.refused + c.skipped + c.cancelled, label: 'refused, skipped or cancelled', className: 'bg-unknown-dot' },
    { key: 'waiting', count: c.waiting, label: 'waiting', className: 'bg-warn-dot' },
    { key: 'open', count: c.running + c.queued, label: c.running ? 'running' : 'queued', className: 'bg-info-dot' },
  ]
  return parts.filter((p) => p.count > 0).map((p) => ({ ...p, pct: total ? (p.count / total) * 100 : 0 }))
}

/** "3 done · 1 failed · 2 waiting" (no zeros); "No devices" for an empty job. */
export function countsText(c: JobCounts): string {
  const bits: string[] = []
  const add = (n: number, word: string) => {
    if (n > 0) bits.push(`${n} ${word}`)
  }
  add(c.ok, 'done')
  add(c.failed, 'failed')
  add(c.expired, 'expired')
  add(c.refused, 'refused')
  add(c.skipped, 'skipped')
  add(c.cancelled, 'cancelled')
  add(c.waiting, 'waiting')
  add(c.running, 'running')
  add(c.queued, 'queued')
  return bits.length ? bits.join(' · ') : 'No devices'
}

/** Short facts from a job's params for its page (script version and hash, package, retry of). */
export function jobFacts(j: Pick<Job, 'kind' | 'params'>): [string, string][] {
  const p = j.params
  const s = (k: string) => (typeof p[k] === 'string' || typeof p[k] === 'number' ? String(p[k]) : null)
  const out: [string, string][] = []
  if (j.kind === 'script.run') {
    if (s('name')) out.push(['Script', `${s('name')} (version ${s('version') ?? '?'})`])
    if (s('sha256')) out.push(['SHA-256', String(p.sha256)])
    out.push(['Runs as', p.run_as === 'user' ? 'The logged-in user' : 'SYSTEM'])
    out.push(['Shell', p.shell === 'cmd' ? 'Command prompt (cmd)' : 'PowerShell'])
  } else if (j.kind === 'software.install') {
    if (s('name')) out.push(['Package', `${s('name')} ${s('version') ?? ''}`.trim()])
    if (s('sha256')) out.push(['SHA-256', String(p.sha256)])
    if (s('install_args')) out.push(['Silent-install arguments', String(p.install_args)])
    if (s('detect_name')) out.push(['Skipped when installed', String(p.detect_name)])
  } else if (j.kind === 'message') {
    if (s('text')) out.push(['Message', String(p.text)])
    if (s('minutes')) out.push(['Shown for', `${s('minutes')} min (or until the user clicks OK)`])
  } else if (j.kind === 'windows.update') {
    out.push(['Updates', p.scope === 'security' ? 'Security, critical and antivirus definition updates' : 'All pending updates'])
    out.push(['Restart after install', p.restart_after ? 'Yes, through the power rules' : 'No'])
  } else if (j.kind === 'agent.push_install') {
    // The per-PC results are in the relay's output below; the password is never stored.
    const targets = Array.isArray(p.targets) ? p.targets.map(String) : []
    if (targets.length) out.push(['PCs', targets.join(', ')])
    if (s('relay_hostname')) out.push(['Relay PC', String(p.relay_hostname)])
    if (s('username')) out.push(['Windows account', `${s('username')} (password not stored)`])
    if (s('installer_version')) out.push(['Orbit version', String(p.installer_version)])
  }
  if (typeof p.after_update_job === 'number') out.push(['Restart after the Windows updates of', `Job #${p.after_update_job}`])
  if (typeof p.retry_of === 'number') out.push(['Retry of', `Job #${p.retry_of}`])
  return out
}

/** First non-empty line of an output, for the table (the full text opens in a dialog). */
export function outputPreview(output: string | null, max = 80): string | null {
  if (!output) return null
  const line = output.split(/\r?\n/).find((l) => l.trim() !== '')
  if (!line) return null
  const t = line.trim()
  return t.length > max ? `${t.slice(0, max - 1)}…` : t
}
