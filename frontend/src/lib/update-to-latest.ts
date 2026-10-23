// "Update to latest" on the device page's Status card (request 146; backend app/update_to_latest.py,
// GET / POST /devices/{id}/agent/update-to-latest). The admin sees a warning, types "update", and the PC's PC Helper is
// brought to the version new installs get, now, also on a trading PC in market hours.
import { apiGet, apiPost } from './api'
import { isLinux } from './status'
import type { DeviceDetail, Permission } from './types'

export const UPDATE_CONFIRM_WORD = 'update'

export interface UpdatePlan {
  /** The PC runs an older PC Helper than the one new installs get: the button shows. */
  outdated: boolean
  /** The button works now; else `blocker` says why not. */
  can_update: boolean
  blocker: string | null
  current_version: string | null
  target_version: string | null
  /** update_now: the PC's own updater is told to update; repair: Repair PC Helper installs it. */
  path: 'update_now' | 'repair' | null
  /** A trading PC while the market is open: the update runs now anyway. */
  market_hours: boolean
  market_hours_note: string | null
  /** "held: ..." when PC Helper updates are on hold for this PC: the admin must confirm first. */
  held?: string | null
  warning_text: string
}

export interface UpdateResult {
  started: boolean
  path: 'update_now' | 'repair'
  message: string
  job_id: number | null
  from_version: string | null
  to_version: string
  market_hours_overridden: boolean
  warning_sent: boolean
  warning_note: string
}

export const updateToLatestApi = {
  plan: (deviceId: number) => apiGet<UpdatePlan>(`/devices/${deviceId}/agent/update-to-latest`),
  /** devices.manage + remote.control, "confirm it's you" (asked by the api layer), and the typed word. */
  run: (deviceId: number, confirmHold = false) =>
    apiPost<UpdateResult>(`/devices/${deviceId}/agent/update-to-latest`, confirmHold ? { confirm: UPDATE_CONFIRM_WORD, confirm_hold: true } : { confirm: UPDATE_CONFIRM_WORD }),
}

/** Whether the typed text is the confirmation word (spaces and capitals do not matter, like the server). */
export function updateConfirmed(typed: string): boolean {
  return typed.trim().toLowerCase() === UPDATE_CONFIRM_WORD
}

/** Who may look for the button: an approved Windows PC with remote control linked, devices.manage + remote.control. */
export function canUpdateToLatest(d: DeviceDetail, can: (p: Permission) => boolean): boolean {
  if (isLinux(d) || d.view_only || d.state !== 'approved' || !d.agent_version) return false
  if (!d.remote?.mesh_node_id) return false
  return can('devices.manage') && can('remote.control')
}

/** What the dialog warns about, in plain words. */
export const UPDATE_WARNING_LINES = [
  'Orbit’s services and the PC Helper icon restart for about a minute.',
  'Nothing restarts the PC.',
  'The people signed in on the PC get a message first.',
  'This runs now, even on a trading PC during market hours.',
]

export const UPDATE_WAY_TEXT: Record<'update_now' | 'repair', string> = {
  update_now: 'The PC’s own updater is told to update now.',
  repair: 'The PC’s updater is not checking in, so Orbit installs the latest PC Helper through remote control (2 to 6 minutes).',
}
