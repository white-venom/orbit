// Phase 3 restrictions (req 27): profiles, assignments, exceptions, unlocks, compliance and blocked activity.
// Types mirror docs/api-contract.md "Restrictions"; the agent side is docs/policy-contract.md. API calls live here.
import { useQuery } from '@tanstack/react-query'
import { apiDelete, apiGet, apiPatch, apiPost, apiPut } from './api'
import type { Job } from './jobs'
import { AGENT_DEVICE_TYPES, isLinux, type StatusView } from './status'
import type { DeviceDetail, DeviceType, Ts } from './types'

export type Mode = 'off' | 'report' | 'enforce'
export type Target = 'default' | 'rdp_hosts' | 'branch' | 'room' | 'device'
export type SettingState =
  | 'ok'
  | 'drift'
  | 'conflict'
  | 'restart_pending'
  | 'waiting_window'
  | 'report_only'
  | 'unlocked'
  | 'not_supported'
  | 'error'
  | 'off'
  | 'not_reported'
export type DeviceState =
  | 'silent'
  | 'drift'
  | 'error'
  | 'pending'
  | 'not_supported'
  | 'not_reported'
  | 'paused'
  | 'report_only'
  | 'compliant'
  | 'off'

/** A program one can tick under Remote tools / Cloud drives (request 143). */
export interface CatalogProgram {
  key: string
  label: string
  group: string // remote | torrent | cloud
  group_label: string
}

/** An admin's own program: a name and a plain .exe file name. */
export interface CustomProgram {
  name: string
  exe: string
}

export interface CatalogSetting {
  key: string
  label: string
  help: string
  rdp_only: boolean
  values: { value: string; label: string }[]
  /** Remote tools / cloud drives: the programs one can tick (older backends: missing). */
  programs?: CatalogProgram[] | null
  max_custom?: number | null
}

export interface Pause {
  on: boolean
  by: string | null
  at: string | null
  reason: string | null
}

export interface ChangeWindow {
  start: string
  end: string
  weekends: boolean
}

export interface RestrictionsSummary {
  as_of: Ts
  paused: Pause
  window: ChangeWindow
  in_window: boolean
  unlock_max_minutes: number
  never_block?: string[] // sites no website list can block (broker and exchange portals)
  market: { open: boolean; segments: string[]; until: string | null }
  catalog: CatalogSetting[]
  rights: { view: boolean; assign: boolean; unlock: boolean; edit_profiles: boolean }
}

export interface ProfileSetting {
  mode: Mode
  value: string
  ssids: string[]
  sites?: string[] // the websites setting: the block list, or the only sites allowed
  /** Remote tools / cloud drives: the ticked programs; null or missing = every program on the list. */
  items?: string[] | null
  /** Remote tools / cloud drives: the admin's own programs. */
  custom?: CustomProgram[]
}

export interface Profile {
  id: number
  name: string
  description: string
  settings: Record<string, ProfileSetting>
  version: number
  created_by: string
  created_at: Ts
  updated_by: string
  updated_at: Ts
  used_by: string[]
  devices: number
}

export interface Effective {
  profile_id: number | null
  profile_name: string | null
  source: string
}

export interface RoomNode {
  id: number
  name: string
  code: string
  profile_id: number | null
  effective: Effective
  devices: number
  can_assign: boolean
}

export interface BranchNode {
  id: number
  name: string
  code: string
  profile_id: number | null
  effective: Effective
  can_assign: boolean
  rooms: RoomNode[]
}

export interface DeviceAssignment {
  device_id: number
  hostname: string
  /** The person at the PC (request 103); older backends: missing. */
  user_name?: string | null
  type: DeviceType
  branch_name: string | null
  room_name: string | null
  profile_id: number
  profile_name: string | null
  can_assign: boolean
}

export interface Assignments {
  default: Effective
  rdp_hosts: Effective
  can_assign_base: boolean
  branches: BranchNode[]
  devices: DeviceAssignment[]
  profiles: { id: number; name: string }[]
}

export interface ComplianceSetting {
  mode: string
  required: string | null
  actual: string | null
  state: SettingState
  detail: string | null
}

export interface ComplianceItem {
  device_id: number
  hostname: string
  alias: string | null
  /** The person at the PC (request 103); older backends: missing. */
  user_name?: string | null
  type: DeviceType
  branch_id: number | null
  branch_name: string | null
  room_id: number | null
  room_name: string | null
  profile_id: number | null
  profile: string | null
  profile_source: string
  state: DeviceState
  settings: Record<string, ComplianceSetting>
  checked_at: Ts | null
  policy_current: boolean
  agent_version: string | null
  unlocks: number
  trading: boolean
  can_manage: boolean
  /** State "silent": its last report (it stopped reporting after a drift). Older backends: missing. */
  silent_since?: Ts | null
}

export interface Compliance {
  as_of: Ts
  items: ComplianceItem[]
  totals: Record<DeviceState | 'devices', number>
}

export interface Unlock {
  id: number
  device_id: number
  hostname: string
  /** The person at the PC (request 103); older backends: missing. */
  user_name?: string | null
  branch_name: string | null
  room_name: string | null
  setting: string
  setting_label: string
  starts_at: Ts
  until: Ts
  reason: string
  created_by: string
  created_at: Ts
  ended_at: Ts | null
  ended_by: string | null
  active: boolean
  can_end: boolean
  job_id?: number | null
}

export interface RestrictionException {
  id: number
  device_id: number
  hostname: string
  branch_name: string | null
  room_name: string | null
  setting: string
  setting_label: string
  mode: Mode
  value: string
  value_label: string
  ssids: string[]
  sites?: string[]
  items?: string[] | null
  custom?: CustomProgram[]
  note: string
  created_by: string // who set it
  created_at: Ts
  until: Ts // when it ends; then the profile applies again
  active: boolean // false: ended (history)
  can_change: boolean
}

export interface Blocked {
  id: number
  device_id: number
  hostname: string
  /** The person at the PC (request 103); older backends: missing. */
  user_name?: string | null
  branch_name: string | null
  room_name: string | null
  at: Ts
  setting: string
  setting_label: string
  what: string
  would: boolean
}

export interface DeviceSetting {
  key: string
  label: string
  mode: Mode
  value: string
  ssids: string[]
  sites?: string[]
  items?: string[] | null
  custom?: CustomProgram[]
  source: string
  source_label: string
  note: string | null
  exception_id: number | null
  exception_until?: Ts | null
  exception_by?: string | null
  required: string | null
  actual: string | null
  state: SettingState
  detail: string | null
  checked_at: Ts | null
  unlock_id: number | null
  unlocked_until: Ts | null
  /** The profile says Enforce, but this PC reports only (not switched to enforce). Older backends: missing. */
  held?: boolean
}

/** "Enforce the blocks on this PC" (user, 23 Oct 2026): off = the PC reports only. */
export interface EnforceState {
  device_id: number
  hostname: string
  on: boolean
  profile_id: number | null
  profile: string | null
  /** The settings it enforces, or would enforce when switched on. */
  held: string[]
  reason: string | null
  until: Ts | null
  set_by: string | null
  set_at: Ts | null
}

/** "Always (until I end it)" (request 159): the server stores it as this far end time. */
export const isAlways = (t: Ts | null | undefined): boolean => !!t && new Date(t).getUTCFullYear() >= 2100

export interface HistoryRow {
  at: Ts
  setting: string
  setting_label: string
  from_state: string | null
  to_state: SettingState
  required: string | null
  actual: string | null
  detail: string | null
}

export interface DeviceRestrictions {
  device_id: number
  hostname: string
  applies: boolean
  reason: string | null
  profile_id: number | null
  profile: string | null
  profile_source: string
  profile_source_label: string
  state: DeviceState
  reported: boolean
  agent_version: string | null
  edition: string | null
  checked_at: Ts | null
  last_fetch_at: Ts | null
  policy_version: string
  applied_version: string | null
  policy_current: boolean
  paused: boolean
  trading: boolean
  stricter_allowed: boolean
  settings: DeviceSetting[]
  unlocks: Unlock[]
  unlock_history: Unlock[]
  exceptions: RestrictionException[]
  history: HistoryRow[]
  blocked: Blocked[]
  usb_devices: { name: string; class: string | null; storage: boolean; vid_pid: string | null }[]
  errors: string[]
  unlock_max_minutes: number
  can_assign: boolean
  can_unlock: boolean
  /** State "silent": its last report, and what that means in plain English. Older backends: missing. */
  silent_since?: Ts | null
  silent_detail?: string | null
  enforce?: EnforceState | null
  can_enforce?: boolean
}

export interface ComplianceQuery {
  state?: string
  branch_id?: number
  room_id?: number
  profile_id?: number
  setting?: string
}

// ---- API -------------------------------------------------------------------------------------------------------

const BASE = '/restrictions'

export const restrictionsApi = {
  summary: () => apiGet<RestrictionsSummary>(`${BASE}/summary`),
  profiles: () => apiGet<{ items: Profile[]; catalog: CatalogSetting[] }>(`${BASE}/profiles`),
  createProfile: (b: { name: string; description: string; settings: Record<string, ProfileSetting> }) =>
    apiPost<Profile>(`${BASE}/profiles`, b),
  updateProfile: (id: number, b: { name?: string; description?: string; settings?: Record<string, ProfileSetting> }) =>
    apiPatch<Profile>(`${BASE}/profiles/${id}`, b),
  deleteProfile: (id: number) => apiDelete<void>(`${BASE}/profiles/${id}`),
  assignments: () => apiGet<Assignments>(`${BASE}/assignments`),
  assign: (b: { target: Target; target_id?: number | null; profile_id: number | null }) =>
    apiPost<Assignments>(`${BASE}/assignments`, b),
  compliance: (q: ComplianceQuery) => apiGet<Compliance>(`${BASE}/compliance`, q as Record<string, string | number | undefined>),
  device: (id: number) => apiGet<DeviceRestrictions>(`${BASE}/devices/${id}`),
  unlocks: (status: 'active' | 'history', deviceId?: number) =>
    apiGet<{ items: Unlock[]; as_of: Ts }>(`${BASE}/unlocks`, { status, device_id: deviceId }),
  unlock: (deviceId: number, b: { setting: string; minutes?: number; always?: boolean; reason: string }) =>
    apiPost<Unlock>(`${BASE}/devices/${deviceId}/unlocks`, b),
  endUnlock: (deviceId: number, unlockId: number) => apiPost<Unlock>(`${BASE}/devices/${deviceId}/unlocks/${unlockId}/end`),
  setException: (
    deviceId: number,
    b: {
      setting: string
      mode: Mode
      value: string
      ssids?: string[]
      sites?: string[]
      items?: string[] | null
      custom?: CustomProgram[]
      note: string
      until?: string
      always?: boolean
    },
  ) =>
    apiPost<RestrictionException>(`${BASE}/devices/${deviceId}/exceptions`, b),
  deleteException: (deviceId: number, setting: string) => apiDelete<void>(`${BASE}/devices/${deviceId}/exceptions/${setting}`),
  exceptions: () => apiGet<RestrictionException[]>(`${BASE}/exceptions`),
  enforceList: (profileId?: number) => apiGet<{ items: EnforceState[] }>(`${BASE}/enforce`, { profile_id: profileId }),
  setEnforce: (deviceId: number, b: { reason: string; until?: string | null }) =>
    apiPut<EnforceState>(`${BASE}/devices/${deviceId}/enforce`, b),
  endEnforce: (deviceId: number) => apiDelete<EnforceState>(`${BASE}/devices/${deviceId}/enforce`),
  blocked: (q: { device_id?: number; setting?: string; days?: number } = {}) =>
    apiGet<{ items: Blocked[]; as_of: Ts }>(`${BASE}/blocked`, q),
  apply: (b: { device_ids?: number[]; branch_ids?: number[]; room_ids?: number[] }) => apiPost<Job>(`${BASE}/apply`, b),
  pause: (b: { on: boolean; reason: string }) =>
    apiPost<{ paused: Pause; job_id: number | null; devices: number }>(`${BASE}/pause`, b),
  settings: (b: { window?: ChangeWindow; unlock_max_minutes?: number; never_block?: string[] }) => apiPatch<RestrictionsSummary>(`${BASE}/settings`, b),
}

export const useRestrictionsSummary = (enabled = true) =>
  useQuery({ queryKey: ['restrictions', 'summary'], queryFn: restrictionsApi.summary, enabled, staleTime: 30_000 })
export const useDeviceRestrictions = (id: number, enabled = true) =>
  useQuery({ queryKey: ['restrictions', 'device', id], queryFn: () => restrictionsApi.device(id), enabled, refetchInterval: 60_000 })

// ---- labels and states -------------------------------------------------------------------------------------------

export const MODE_LABEL: Record<Mode, string> = { off: 'Off', report: 'Report only', enforce: 'Enforce' }
export const MODE_HELP: Record<Mode, string> = {
  off: 'Orbit leaves this alone (and puts back what was there before, if it had changed it).',
  report: 'Nothing changes on the PC. It reports what it would change.',
  enforce: 'Orbit sets it on the PC and puts it back within 15 minutes if someone changes it.',
}

export const settingStateView: Record<SettingState, StatusView & { help: string }> = {
  ok: { kind: 'ok', label: 'OK', help: 'The PC has the required value.' },
  drift: { kind: 'warn', label: 'Drift', help: 'Changed on the PC. Orbit puts it back within 15 minutes.' },
  conflict: {
    kind: 'crit',
    label: 'Conflict',
    help: 'Put back 3 or more times in 24 hours and it keeps changing back: a local admin or a local Group Policy changes it.',
  },
  restart_pending: { kind: 'warn', label: 'Restart pending', help: 'Set; takes full effect after the next restart.' },
  waiting_window: {
    kind: 'info',
    label: 'Waiting for window',
    help: 'A stricter change on a Trading PC waits until the market is closed and the change window is open.',
  },
  report_only: { kind: 'info', label: 'Report only', help: 'Nothing changes on the PC; it reports what it would change.' },
  unlocked: { kind: 'info', label: 'Unlocked', help: 'Switched off for a time by an unlock.' },
  not_supported: {
    kind: 'unknown',
    label: 'Not supported',
    help: 'This PC cannot do it (Windows edition, no Wi-Fi, not an RDP host...). See the detail.',
  },
  error: { kind: 'crit', label: 'Error', help: 'The agent could not apply or read it. See the detail.' },
  off: { kind: 'unknown', label: 'Off', help: 'Orbit leaves this setting alone.' },
  not_reported: { kind: 'unknown', label: 'Not reported', help: 'The PC has not reported this setting yet.' },
}

export const deviceStateView: Record<DeviceState, StatusView & { help: string }> = {
  silent: {
    kind: 'crit',
    label: 'Silent',
    help: 'Stopped sending its restriction report after a drift or a blocked item: the policy task may have been stopped. Its next report clears this.',
  },
  compliant: { kind: 'ok', label: 'Compliant', help: 'Every enforced setting has the required value.' },
  drift: { kind: 'crit', label: 'Drift', help: 'An enforced setting was changed on the PC.' },
  error: { kind: 'crit', label: 'Error', help: 'The agent could not apply or read a setting.' },
  pending: { kind: 'warn', label: 'Waiting', help: 'A change waits for a restart or for the change window.' },
  not_supported: { kind: 'warn', label: 'Not supported', help: 'An enforced setting cannot work on this PC.' },
  not_reported: {
    kind: 'unknown',
    label: 'Not reported',
    help: 'The PC has not reported yet. Restrictions need Orbit agent 0.3.0 or later.',
  },
  paused: { kind: 'warn', label: 'Paused', help: 'The emergency pause is on: every restriction is off.' },
  report_only: { kind: 'info', label: 'Report only', help: 'Nothing is enforced on this PC yet.' },
  off: { kind: 'unknown', label: 'No restrictions', help: 'Its profile has every setting off.' },
}

/** The compliance filter: overall states first, then the per-setting ones (used together with a setting). */
export const DEVICE_STATE_FILTERS: DeviceState[] = [
  'silent',
  'drift',
  'error',
  'pending',
  'not_supported',
  'report_only',
  'compliant',
  'not_reported',
  'paused',
  'off',
]
export const SETTING_STATE_FILTERS: SettingState[] = [
  'ok',
  'drift',
  'conflict',
  'restart_pending',
  'waiting_window',
  'report_only',
  'unlocked',
  'not_supported',
  'error',
  'not_reported',
]

export const SOURCE_LABEL: Record<string, string> = {
  exception: 'Exception',
  device: 'This PC',
  rdp_hosts: 'RDP servers and shared PCs',
  room: 'Room',
  branch: 'Branch',
  default: 'Default for everyone',
  none: 'No profile',
}

/** The label of a setting's value ("read_only" → "Read only", screen lock "10" → "10 min"). */
export function valueLabel(catalog: CatalogSetting[] | undefined, key: string, value: string | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—'
  const s = catalog?.find((c) => c.key === key)
  const known = s?.values.find((v) => v.value === value)?.label
  if (known) return known
  if (key === 'screen_lock' && /^\d+$/.test(value)) return `${value} min`
  return value.replace(/_/g, ' ')
}

export function settingLabel(catalog: CatalogSetting[] | undefined, key: string): string {
  return catalog?.find((c) => c.key === key)?.label ?? key.replace(/_/g, ' ')
}

/** "1 h 20 min left" / "12 min left" / "Ended" from now until `until`. */
export function countdown(until: string, now: number = Date.now()): string {
  const ms = Date.parse(until) - now
  if (Number.isNaN(ms) || ms <= 0) return 'Ended'
  const total = Math.ceil(ms / 60_000)
  const h = Math.floor(total / 60)
  const m = total % 60
  if (h === 0) return `${m} min left`
  return m === 0 ? `${h} h left` : `${h} h ${m} min left`
}

/** Unlock lengths offered on the device page, within the limit (minutes). */
export function unlockChoices(max: number): { minutes: number; label: string }[] {
  const all = [15, 30, 60, 120, 240, 480, 720, 1440]
  const out = all.filter((m) => m <= max).map((m) => ({ minutes: m, label: durationLabel(m) }))
  if (!out.some((o) => o.minutes === max)) out.push({ minutes: max, label: durationLabel(max) })
  return out
}

export function durationLabel(minutes: number): string {
  if (minutes < 60) return `${minutes} minutes`
  const h = Math.floor(minutes / 60)
  const m = minutes % 60
  const hours = `${h} ${h === 1 ? 'hour' : 'hours'}`
  return m ? `${hours} ${m} min` : hours
}

/** How open a profile value is, for the colours of the compare table (request 174): open = works as normal, limited =
 * partly blocked, blocked = not possible once enforced, neutral = not set / a number. */
export type ValueTone = 'open' | 'limited' | 'blocked' | 'neutral'
export function valueTone(key: string, s: ProfileSetting | undefined): ValueTone {
  if (!s || s.mode === 'off') return 'neutral'
  if (key === 'screen_lock') return s.value === 'off' ? 'open' : 'neutral'
  if (key === 'wifi_office_only') return s.value === 'on' ? 'limited' : 'open'
  if (s.value === 'allowed' || s.value === 'any') return 'open'
  if (s.value === 'blocked' || s.value === 'block_all' || s.value === 'off') return 'blocked'
  return 'limited'
}

/** The settings whose value or mode differ between the given profiles (the compare table's "Only differences"). */
export function differingKeys(catalog: CatalogSetting[], profiles: Profile[]): Set<string> {
  const out = new Set<string>()
  for (const c of catalog) {
    const seen = new Set(profiles.map((p) => { const s = p.settings[c.key]; return s && s.mode !== 'off' ? `${s.mode}|${s.value}` : 'off' }))
    if (seen.size > 1) out.add(c.key)
  }
  return out
}

/** A profile setting in words: "Enforce: Read only", "Report only: Block programs", "Off". */
export function settingSummary(catalog: CatalogSetting[] | undefined, key: string, s: ProfileSetting | undefined): string {
  if (!s || s.mode === 'off') return 'Off'
  const v = valueLabel(catalog, key, s.value)
  const ssids = key === 'wifi_office_only' && s.value === 'on' && s.ssids.length ? ` (${s.ssids.join(', ')})` : ''
  const n = s.sites?.length ?? 0
  const sites = key === 'websites' ? ` (${n} ${n === 1 ? 'site' : 'sites'})` : ''
  const def = catalog?.find((c) => c.key === key)
  const progs = def?.programs?.length && s.value === 'blocked' ? ` (${programShortText(def.programs, s.items, s.custom)})` : ''
  return `${MODE_LABEL[s.mode]}: ${v}${ssids}${sites}${progs}`
}

/** "26 of 27 programs", "27 of 27 programs + 2 own" (the profile cards and the device page). */
export function programShortText(programs: CatalogProgram[], items: string[] | null | undefined, custom: CustomProgram[] | undefined): string {
  const own = custom?.length ?? 0
  return `${tickedPrograms(programs, items).length} of ${programs.length} programs${own ? ` + ${own} own` : ''}`
}

/** Which programs in words, for a tooltip: "Blocked: AnyDesk, TeamViewer. Not blocked: VNC. Own: Office VPN (vpn.exe)." */
export function programListText(programs: CatalogProgram[], items: string[] | null | undefined, custom: CustomProgram[] | undefined): string {
  const on = tickedPrograms(programs, items)
  const names = (keys: string[]) => programs.filter((p) => keys.includes(p.key)).map((p) => p.label).join(', ')
  const off = programs.map((p) => p.key).filter((k) => !on.includes(k))
  const parts = [`Blocked: ${on.length ? names(on) : 'none of the listed programs'}.`]
  if (off.length) parts.push(`Not blocked: ${names(off)}.`)
  if (custom?.length) parts.push(`Own: ${custom.map((c) => `${c.name} (${c.exe})`).join(', ')}.`)
  return parts.join(' ')
}

// ---- program lists of Remote tools / Cloud drives (request 143). The rule for own programs is the server's
// restriction_programs.custom_problem and the agent's Test-PolCustomShape.

export const CUSTOM_MAX = 50
const CUSTOM_NAME_RE = /^[A-Za-z0-9 ._-]+$/
const CUSTOM_EXE_RE = /^[A-Za-z0-9][A-Za-z0-9 ._-]*\.exe$/i
/** Windows and Orbit programs no own entry may name (the server's PROTECTED_EXE; the PC also checks its Windows folders). */
const PROTECTED_EXE = new Set([
  'explorer', 'svchost', 'lsass', 'lsaiso', 'csrss', 'winlogon', 'wininit', 'services', 'smss', 'dwm', 'conhost',
  'taskhostw', 'sihost', 'ctfmon', 'fontdrvhost', 'logonui', 'userinit', 'rundll32', 'dllhost', 'spoolsv', 'audiodg',
  'runtimebroker', 'searchhost', 'searchindexer', 'startmenuexperiencehost', 'shellexperiencehost', 'wmiprvse',
  'taskmgr', 'mmc', 'msiexec', 'regedit', 'reg', 'sc', 'schtasks', 'netsh', 'gpupdate', 'cmd', 'powershell',
  'powershell_ise', 'pwsh', 'wscript', 'cscript', 'mstsc', 'rdpclip', 'msmpeng', 'mpcmdrun', 'securityhealthservice',
  'securityhealthsystray', 'smartscreen', 'orbit', 'orbit-setup', 'orbitsetup', 'zabbix_agent2', 'zabbix_agentd',
  'meshagent', 'meshcentral',
])

/** The ticked programs: `items` null / missing = every program on the list. */
export function tickedPrograms(programs: CatalogProgram[], items: string[] | null | undefined): string[] {
  if (items == null) return programs.map((p) => p.key)
  return programs.filter((p) => items.includes(p.key)).map((p) => p.key)
}

/** What the server stores for a checklist: null when every program is ticked (also ones added later), else the keys. */
export function itemsFor(programs: CatalogProgram[], ticked: string[]): string[] | null {
  const keys = programs.filter((p) => ticked.includes(p.key)).map((p) => p.key)
  return keys.length === programs.length ? null : keys
}

/** "26 of 27 blocked", "All 27 blocked, plus 2 of your own". */
export function programCountText(programs: CatalogProgram[], items: string[] | null | undefined, custom: CustomProgram[] | undefined): string {
  const n = tickedPrograms(programs, items).length
  const own = custom?.length ?? 0
  const base = n === programs.length ? `all ${programs.length} blocked` : `${n} of ${programs.length} blocked`
  return own ? `${base}, plus ${own} of your own` : base
}

/** Why an own program is refused, or null. `others`: the own programs already on the list. */
export function customProgramProblem(name: string, exe: string, others: CustomProgram[] = []): string | null {
  const n = name.trim()
  const x = exe.trim()
  if (!n) return 'Give the program a name'
  if (n.length > 64 || !CUSTOM_NAME_RE.test(n)) return 'The name may have letters, digits, spaces and . _ - (at most 64 characters)'
  if (!x) return 'Give its .exe file name, e.g. tool.exe'
  if (/[\\/:]/.test(x)) return 'Only the file name, without a folder (e.g. tool.exe)'
  if (x.length > 64 || !CUSTOM_EXE_RE.test(x)) return 'A plain file name ending in .exe (letters, digits, spaces and . _ -; at most 64 characters)'
  const key = x.toLowerCase().replace(/\.exe$/, '')
  if (PROTECTED_EXE.has(key)) return 'This is a Windows or Orbit program; Orbit never blocks it'
  if (others.some((c) => c.exe.toLowerCase() === x.toLowerCase())) return 'This program is already on the list'
  if (others.length >= CUSTOM_MAX) return `At most ${CUSTOM_MAX} programs of your own`
  return null
}

// ---- website lists (the `websites` setting). The rule is the server's text_rules.site_problem and the agent's Test-PolSite.

export const SITE_MAX = 900
const SITE_LABEL = '[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
const SITE_RE = new RegExp(
  `^(https?://)?(\\.)?(${SITE_LABEL}(?:\\.${SITE_LABEL})*)(?::(\\d{1,5}))?(/[A-Za-z0-9\\-._~%/+=,;:@!$()&]*)?$`,
)

/** The saved form of a typed site: trimmed, scheme and host in lower case, a leading "*." dropped. */
export function normalizeSite(raw: string): string {
  let text = raw.trim()
  if (text.startsWith('*.')) text = text.slice(2)
  else text = text.replace('://*.', '://')
  const m = /^([A-Za-z]+:\/\/)?([^/]*)(.*)$/.exec(text)
  return m ? (m[1] ?? '').toLowerCase() + m[2].toLowerCase() + m[3] : text
}

/** Why a (normalized) site pattern is refused, or null. */
export function siteProblem(site: string): string | null {
  if (!site) return 'it is empty'
  if (site.length > 200) return 'it is longer than 200 characters'
  if (site.includes('*')) return 'only a leading "*." is allowed (site.com already covers its subdomains)'
  const m = SITE_RE.exec(site)
  if (!m) return 'use a site like example.com, .example.com, https://example.com/page or example.com:8443'
  if (m[4] !== undefined && (Number(m[4]) < 1 || Number(m[4]) > 65535)) return 'the port must be 1 to 65535'
  return null
}

/** The text of a list editor (one site per line; spaces and commas also separate) as normalized, de-duplicated sites. */
export function parseSiteText(text: string): string[] {
  const out: string[] = []
  for (const part of text.split(/[\s,;]+/)) {
    if (!part) continue
    const site = normalizeSite(part)
    if (!out.includes(site)) out.push(site)
  }
  return out
}

/** The first problem of a list editor's text (a message with the site in it), or null. `needOne`: allow-only needs a site. */
export function siteListError(text: string, needOne = false): string | null {
  const sites = parseSiteText(text)
  for (const s of sites) {
    const p = siteProblem(s)
    if (p) return `"${s.slice(0, 40)}" is refused: ${p}`
  }
  if (sites.length > SITE_MAX) return `At most ${SITE_MAX} sites in one list (this has ${sites.length})`
  if (needOne && sites.length === 0) return 'Add at least one site before enforcing allow only'
  return null
}

/** Why a profile can't be saved, or null: enforcing "office Wi-Fi only" needs at least one network name. */
export function profileError(name: string, settings: Record<string, ProfileSetting>): string | null {
  if (name.trim().length < 2) return 'Give the profile a name (at least 2 characters)'
  const wifi = settings.wifi_office_only
  if (wifi && wifi.mode === 'enforce' && wifi.value === 'on' && wifi.ssids.length === 0)
    return 'Wi-Fi: add at least one office network (SSID) before enforcing office Wi-Fi only'
  const web = settings.websites
  if (web && web.mode !== 'off') {
    const bad = (web.sites ?? []).map((s) => siteProblem(s)).find(Boolean)
    if (bad) return `Websites: ${bad}`
    if ((web.sites ?? []).length > SITE_MAX) return `Websites: at most ${SITE_MAX} sites in one list`
    if (web.mode === 'enforce' && web.value === 'allow' && (web.sites ?? []).length === 0)
      return 'Websites: add at least one site before enforcing allow only'
  }
  for (const [key, label] of [['remote_tools', 'Remote tools'], ['cloud_drives', 'Cloud drives']] as const) {
    const custom = settings[key]?.custom ?? []
    if (custom.length > CUSTOM_MAX) return `${label}: at most ${CUSTOM_MAX} programs of your own`
    for (let i = 0; i < custom.length; i++) {
      const bad = customProgramProblem(custom[i].name, custom[i].exe, custom.slice(0, i))
      if (bad) return `${label}: "${custom[i].exe || custom[i].name}": ${bad}`
    }
  }
  return null
}

/** Rights that open the restriction views (the same as lib/control.ts RESTRICTION_PERMS). */
const READ_RIGHTS = ['restrictions.view', 'restrictions.assign', 'restrictions.unlock'] as const

/**
 * The device page's Restrictions tab: approved Windows devices with the Orbit agent, for users with a restriction
 * right. Linux devices have no restriction engine.
 */
export function hasRestrictionsTab(
  d: Pick<DeviceDetail, 'state' | 'discovered_by' | 'type'> & Parameters<typeof isLinux>[0],
  can: (p: (typeof READ_RIGHTS)[number]) => boolean,
): boolean {
  return (
    READ_RIGHTS.some((r) => can(r)) &&
    d.state === 'approved' &&
    d.discovered_by === 'agent' &&
    AGENT_DEVICE_TYPES.includes(d.type) &&
    !isLinux(d)
  )
}

/** "Head Office → IT" or "—". */
export function placeText(branch: string | null, room: string | null): string {
  if (!branch) return '—'
  return room ? `${branch} → ${room}` : branch
}

/** The compliance summary in words for the page header, e.g. "130 of 150 compliant". */
export function compliantText(t: Compliance['totals'] | undefined): string {
  if (!t) return ''
  return `${t.compliant} of ${t.devices} ${t.devices === 1 ? 'PC' : 'PCs'} compliant`
}
