// "Hold PC Helper updates" on one PC (backend app/update_hold.py, routers/update_hold.py): until a date, or until the
// PC restarts. Held PCs get no automatic rollout and no Install / update PC Helper; "Update to latest" asks first.
import { apiDelete, apiGet, apiPut } from './api'
import { isLinux } from './status'
import type { DeviceDetail, Permission } from './types'

export interface UpdateHold {
  held: boolean
  /** "held: <reason> (until ...)" */
  text: string | null
  reason: string | null
  until: string | null
  until_restart: boolean
  set_by: string | null
  set_at: string | null
}

export type HoldMode = 'restart' | 'date'

export const updateHoldApi = {
  get: (deviceId: number) => apiGet<UpdateHold>(`/devices/${deviceId}/agent/update-hold`),
  /** devices.manage and "confirm it's you" (asked by the api layer). */
  set: (deviceId: number, mode: HoldMode, reason: string, until?: string) =>
    apiPut<UpdateHold>(`/devices/${deviceId}/agent/update-hold`, mode === 'date' ? { mode, reason, until } : { mode, reason }),
  clear: (deviceId: number) => apiDelete<UpdateHold>(`/devices/${deviceId}/agent/update-hold`),
}

/** Who sees the control: an approved Windows PC with the Orbit agent, and devices.manage. */
export function canHoldUpdates(d: DeviceDetail, can: (p: Permission) => boolean): boolean {
  if (isLinux(d) || d.view_only || d.state !== 'approved' || !d.agent_version) return false
  return can('devices.manage')
}

/** The latest date the server accepts (90 days ahead) and today, as yyyy-mm-dd for a date field. */
export function holdDateRange(now = new Date()): { min: string; max: string } {
  const iso = (t: Date) => t.toISOString().slice(0, 10)
  const min = new Date(now.getTime() + 24 * 3600 * 1000)
  const max = new Date(now.getTime() + 90 * 24 * 3600 * 1000)
  return { min: iso(min), max: iso(max) }
}
