// Power (Phase 2 step 4): restart, shut down, sleep, wake, stop a pending restart, "never switch off", and power
// schedules. API calls and types for components/power-menu.tsx and pages/power-schedules.tsx (docs/api-contract.md
// "Power").
import { useQuery } from '@tanstack/react-query'
import { apiDelete, apiGet, apiPatch, apiPost } from './api'
import { absoluteTime } from './format'
import type { DeviceDetail, DeviceType, Ts } from './types'
import type { WakeReadiness } from './wake'

export type PowerAction = 'restart' | 'shutdown' | 'sleep' | 'wake' | 'cancel'
export type GuardedAction = 'restart' | 'shutdown' | 'sleep'
export type ScheduleAction = 'shutdown' | 'restart'
export type DayKey = 'mon' | 'tue' | 'wed' | 'thu' | 'fri' | 'sat' | 'sun'
export type ScheduleTarget = 'all' | 'branches' | 'rooms' | 'devices'
export type JobTargetStatus = 'queued' | 'waiting' | 'running' | 'ok' | 'failed' | 'refused' | 'skipped' | 'cancelled' | 'expired'

export interface PowerJobTarget {
  id: number
  device_id: number
  hostname: string
  branch_name: string | null
  room_name: string | null
  status: JobTargetStatus
  reason: string | null
  output: string | null
  exit_code: number | null
  attempts: number
  started_at: Ts | null
  finished_at: Ts | null
}

/** The contract's Job plus its targets. */
export interface PowerJob {
  id: number
  kind: string
  title: string
  status: 'queued' | 'running' | 'done' | 'cancelled'
  forced: boolean
  created_by: string
  created_at: Ts
  started_at: Ts | null
  finished_at: Ts | null
  expires_at: Ts | null
  schedule_id: number | null
  params: Record<string, unknown>
  counts: Record<JobTargetStatus | 'total', number>
  targets: PowerJobTarget[]
}

export interface PowerInfo {
  device_id: number
  hostname: string
  power_protect: boolean
  /** Marked "Trading PC": restart, shutdown and sleep are refused in market hours on any network. */
  trading_pc?: boolean
  /** Name of the device's category (null = none). Trading PC = its category is protected in market hours. */
  category?: string | null
  /** The default warning in minutes (setting power.warn_minutes). */
  warn_minutes: number
  market_hours_guard: boolean
  /** The device's Orbit agent reported its MeshCentral id (without it Orbit can't reach the PC). */
  linked: boolean
  /** Not linked: why, e.g. "This PC's Orbit agent is older than 0.2.1: update it to link remote control". */
  link_reason?: string | null
  online: boolean | null
  users: number | null
  remote_users: number
  /** Why the guard rules refuse the action now (null: allowed). */
  refusals: Record<GuardedAction, string | null>
  /** Why there is nothing to do ("The PC is off", "Already on"). */
  skips: Record<PowerAction, string | null>
  can_force: boolean
  as_of: Ts
  /** Can Orbit wake it again after a Sleep (lib/wake.ts); null = not a PC or server with the agent. */
  wake?: WakeReadiness | null
  /** The user may run "Fix wake settings" (devices.manage). */
  can_fix_wake?: boolean
  /** Why "Fix wake settings" is refused now (a trading PC in market hours). */
  fix_wake_refusal?: string | null
  /** "N people are signed in; their session will drop for a few seconds" (null = nobody): Fix wake settings needs a tick for it. */
  fix_wake_users?: string | null
}

export interface NamedRef {
  id: number
  name: string
}

export interface PowerScheduleInput {
  name: string
  action: ScheduleAction
  /** "21:00", 24 h, India time */
  time_ist: string
  days: DayKey[]
  target: ScheduleTarget
  target_ids: number[]
  exclude_device_ids: number[]
  warn_minutes: number
  skip_if_user_active: boolean
  enabled: boolean
}

export interface PowerSchedule extends PowerScheduleInput {
  id: number
  targets: NamedRef[]
  excludes: NamedRef[]
  created_by: string
  created_at: Ts
  updated_at: Ts
  last_run_at: Ts | null
  last_job_id: number | null
  next_run_at: Ts | null
}

export interface PowerScheduleList {
  items: PowerSchedule[]
  total: number
  warn_minutes_default: number
}

export interface PreviewDevice {
  id: number
  hostname: string
  type: DeviceType
  branch_name: string | null
  room_name: string | null
  reason: string | null
}

export interface SchedulePreview {
  schedule_id: number
  action: ScheduleAction
  included: PreviewDevice[]
  refused: PreviewDevice[]
  skipped: PreviewDevice[]
  left_out: PreviewDevice[]
  as_of: Ts
}

export interface PowerRunInput {
  action: PowerAction
  warn_minutes?: number
  force?: boolean
  /** Sleep: also PCs Orbit may not be able to wake again (otherwise they are refused with the reason). */
  confirm_no_wake?: boolean
}

export const powerApi = {
  info: (id: number) => apiGet<PowerInfo>(`/devices/${id}/power`),
  run: (id: number, b: PowerRunInput) => apiPost<PowerJob>(`/devices/${id}/power`, b),
  runMany: (b: PowerRunInput & { device_ids: number[] }) => apiPost<PowerJob>('/power/run', b),
  protect: (id: number, on: boolean) => apiPost<{ device_id: number; power_protect: boolean }>(`/devices/${id}/power-protect`, { on }),
  tradingPc: (id: number, on: boolean) => apiPost<{ device_id: number; trading_pc: boolean }>(`/devices/${id}/trading-pc`, { on }),
  schedules: () => apiGet<PowerScheduleList>('/power/schedules'),
  createSchedule: (b: PowerScheduleInput) => apiPost<PowerSchedule>('/power/schedules', b),
  updateSchedule: (id: number, b: Partial<PowerScheduleInput>) => apiPatch<PowerSchedule>(`/power/schedules/${id}`, b),
  deleteSchedule: (id: number) => apiDelete<void>(`/power/schedules/${id}`),
  preview: (id: number) => apiGet<SchedulePreview>(`/power/schedules/${id}/preview`),
  runNow: (id: number) => apiPost<PowerJob>(`/power/schedules/${id}/run-now`),
}

export const usePowerInfo = (id: number, enabled = true) =>
  useQuery({ queryKey: ['power-info', id], queryFn: () => powerApi.info(id), enabled, staleTime: 15_000, refetchInterval: 60_000 })
export const usePowerSchedules = () =>
  useQuery({ queryKey: ['power-schedules'], queryFn: powerApi.schedules, staleTime: 15_000, refetchInterval: 60_000 })

/** Where a job's progress shows (the Jobs page). */
export const jobPath = (id: number) => `/control/jobs/${id}`

// ---- the device's Power menu -----------------------------------------------------------------------------------

/** Device types Orbit can switch (they run the Orbit agent). */
export const POWER_TYPES: DeviceType[] = ['pc', 'rdp_client', 'shared_pc', 'server', 'rdp_server']

/** The Power menu shows on approved agent PCs and servers the user may control (not on view-only servers). */
export function showsPowerMenu(d: Pick<DeviceDetail, 'type' | 'discovered_by' | 'view_only' | 'state'>): boolean {
  return d.state === 'approved' && !d.view_only && POWER_TYPES.includes(d.type) && (d.discovered_by ?? 'agent') === 'agent'
}

export const ACTIONS: PowerAction[] = ['restart', 'shutdown', 'sleep', 'wake', 'cancel']

export const actionLabel: Record<PowerAction, string> = {
  restart: 'Restart',
  shutdown: 'Shut down',
  sleep: 'Sleep',
  wake: 'Wake',
  cancel: 'Stop a pending restart or shutdown',
}

export const WAKE_HINT =
  'Wake-on-LAN works once the PC’s BIOS and network card allow it, and another PC with the Orbit agent is on in the same network.'

export function isGuarded(a: PowerAction): a is GuardedAction {
  return a === 'restart' || a === 'shutdown' || a === 'sleep'
}

export function hasWarning(a: PowerAction): boolean {
  return a === 'restart' || a === 'shutdown'
}

/** Dialog title, naming the action and the device. */
export function confirmTitle(a: PowerAction, host: string): string {
  switch (a) {
    case 'restart':
      return `Restart ${host}?`
    case 'shutdown':
      return `Shut down ${host}?`
    case 'sleep':
      return `Put ${host} to sleep?`
    case 'wake':
      return `Wake ${host}?`
    case 'cancel':
      return `Stop the pending restart or shutdown on ${host}?`
  }
}

export function confirmLabel(a: PowerAction, warn: number): string {
  switch (a) {
    case 'restart':
      return warn > 0 ? `Restart in ${warn} min` : 'Restart now'
    case 'shutdown':
      return warn > 0 ? `Shut down in ${warn} min` : 'Shut down now'
    case 'sleep':
      return 'Sleep now'
    case 'wake':
      return 'Send wake-up'
    case 'cancel':
      return 'Stop the countdown'
  }
}

/** The text Windows shows the logged-in users (the same words the server sends). */
export function warnMessage(a: 'restart' | 'shutdown', minutes: number): string {
  return `IT will ${a === 'restart' ? 'restart' : 'shut down'} this PC in ${minutes} ${minutes === 1 ? 'minute' : 'minutes'}. Save your work.`
}

/** What happens, in one or two sentences. */
export function describeAction(a: PowerAction, warn: number): string {
  switch (a) {
    case 'restart':
    case 'shutdown': {
      const verb = a === 'restart' ? 'restarts' : 'shuts down'
      return warn > 0
        ? `Everyone logged in sees a ${warn}-minute countdown with “${warnMessage(a, warn)}” Then the PC ${verb}.`
        : `The PC ${verb} at once, without a warning. Unsaved work is lost.`
    }
    case 'sleep':
      return 'The PC goes to sleep at once. Open programs stay open; nothing is lost.'
    case 'wake':
      return 'Orbit sends the wake-up signal. The PC shows as online once it has started.'
    case 'cancel':
      return 'Stops a restart or shutdown countdown that is running on the PC. If none is running, nothing happens.'
  }
}

export const WARN_CHOICES = [0, 1, 2, 5, 10, 15, 30]

/** The choices, with the default (setting) added when it isn't one of them. */
export function warnChoices(defaultMinutes: number): number[] {
  return [...new Set([...WARN_CHOICES, defaultMinutes])].sort((a, b) => a - b)
}

export function warnLabel(m: number): string {
  if (m <= 0) return 'No warning (at once)'
  return m === 1 ? '1 minute' : `${m} minutes`
}

export type PowerOutcome =
  | { kind: 'started'; message: string }
  | { kind: 'refused'; reason: string }
  | { kind: 'skipped'; reason: string }

/** What happened to a one-device power job right after it was made. */
export function outcomeOf(job: PowerJob, a: PowerAction, host: string): PowerOutcome {
  const t = job.targets[0]
  if (t?.status === 'refused') return { kind: 'refused', reason: t.reason ?? 'Refused by the power rules' }
  if (t?.status === 'skipped') return { kind: 'skipped', reason: t.reason ?? 'Nothing to do' }
  const what: Record<PowerAction, string> = {
    restart: `Restart of ${host} started`,
    shutdown: `Shutdown of ${host} started`,
    sleep: `Sleep sent to ${host}`,
    wake: `Wake-up sent to ${host}`,
    cancel: `Stop sent to ${host}`,
  }
  return { kind: 'started', message: job.forced ? `${what[a]} (forced)` : what[a] }
}

// ---- schedules ---------------------------------------------------------------------------------------------------

export const DAY_KEYS: DayKey[] = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']
export const dayShort: Record<DayKey, string> = {
  mon: 'Mon',
  tue: 'Tue',
  wed: 'Wed',
  thu: 'Thu',
  fri: 'Fri',
  sat: 'Sat',
  sun: 'Sun',
}
export const dayLong: Record<DayKey, string> = {
  mon: 'Monday',
  tue: 'Tuesday',
  wed: 'Wednesday',
  thu: 'Thursday',
  fri: 'Friday',
  sat: 'Saturday',
  sun: 'Sunday',
}
export const WEEKDAYS: DayKey[] = ['mon', 'tue', 'wed', 'thu', 'fri']

export function daysLabel(days: DayKey[]): string {
  const set = new Set(days)
  const ordered = DAY_KEYS.filter((d) => set.has(d))
  if (ordered.length === 7) return 'Every day'
  if (ordered.length === 5 && WEEKDAYS.every((d) => set.has(d))) return 'Mon–Fri'
  if (ordered.length === 6 && !set.has('sun')) return 'Mon–Sat'
  if (ordered.length === 2 && set.has('sat') && set.has('sun')) return 'Weekends'
  return ordered.map((d) => dayShort[d]).join(', ')
}

export function scheduleWhen(s: Pick<PowerSchedule, 'days' | 'time_ist'>): string {
  return `${daysLabel(s.days)} at ${s.time_ist}`
}

export const scheduleActionLabel: Record<ScheduleAction, string> = { shutdown: 'Shut down', restart: 'Restart' }

const targetNoun: Record<Exclude<ScheduleTarget, 'all'>, [string, string]> = {
  branches: ['branch', 'branches'],
  rooms: ['room', 'rooms'],
  devices: ['device', 'devices'],
}

/** "Branch 1, Branch 2", "4 rooms", "All PCs and servers", plus "(2 excluded)". */
export function targetSummary(s: Pick<PowerSchedule, 'target' | 'targets' | 'excludes'>): string {
  let text: string
  if (s.target === 'all') text = 'All PCs and servers'
  else if (s.targets.length <= 2) text = s.targets.map((t) => t.name).join(', ') || 'Nothing picked'
  else text = `${s.targets.length} ${targetNoun[s.target][1]}`
  return s.excludes.length ? `${text} (${s.excludes.length} excluded)` : text
}

export function targetKindLabel(t: ScheduleTarget): string {
  return t === 'all' ? 'All PCs and servers' : t === 'branches' ? 'Branches' : t === 'rooms' ? 'Rooms' : 'Devices'
}

export function nextRunLabel(s: Pick<PowerSchedule, 'enabled' | 'next_run_at'>): string {
  if (!s.enabled) return 'Paused'
  return s.next_run_at ? absoluteTime(s.next_run_at) : 'Not planned'
}

/** Client-side check of the add / edit form; the server checks again. Returns field -> message. */
export function validateSchedule(v: PowerScheduleInput): Partial<Record<keyof PowerScheduleInput, string>> {
  const errors: Partial<Record<keyof PowerScheduleInput, string>> = {}
  if (!v.name.trim()) errors.name = 'Give the schedule a name'
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(v.time_ist)) errors.time_ist = 'Use a 24-hour time, e.g. 21:00'
  if (v.days.length === 0) errors.days = 'Pick at least one day'
  if (v.target !== 'all' && v.target_ids.length === 0) errors.target_ids = `Pick at least one ${targetNoun[v.target][0]}`
  return errors
}

export function emptySchedule(warnDefault: number): PowerScheduleInput {
  return {
    name: '',
    action: 'shutdown',
    time_ist: '21:00',
    days: [...WEEKDAYS],
    target: 'rooms',
    target_ids: [],
    exclude_device_ids: [],
    warn_minutes: warnDefault,
    skip_if_user_active: true,
    enabled: true,
  }
}

export function scheduleInput(s: PowerSchedule): PowerScheduleInput {
  return {
    name: s.name,
    action: s.action,
    time_ist: s.time_ist,
    days: [...s.days],
    target: s.target,
    target_ids: [...s.target_ids],
    exclude_device_ids: [...s.exclude_device_ids],
    warn_minutes: s.warn_minutes,
    skip_if_user_active: s.skip_if_user_active,
    enabled: s.enabled,
  }
}

/** A run-now result in one line: "12 switching, 2 refused, 3 skipped". */
export function runSummary(job: PowerJob): string {
  const c = job.counts
  const parts = [`${c.queued + c.waiting + c.running + c.ok} switching`]
  if (c.refused) parts.push(`${c.refused} refused`)
  if (c.skipped) parts.push(`${c.skipped} skipped`)
  return parts.join(', ')
}
