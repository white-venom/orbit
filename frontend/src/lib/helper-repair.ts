// Repair PC Helper (request 142; backend app/helper_repair.py, POST /devices/{id}/agent/repair-helper).
import { apiPost } from './api'
import { isLinux } from './status'
import type { DeviceDetail, Permission } from './types'

export const REPAIR_HELPER_TEXT =
  'Orbit downloads the current PC Helper installer to the PC through remote control and runs it as an administrator: an upgrade in place when PC Helper is installed, else a fresh install with this PC’s own details. Remote control itself is not touched, the PC is never restarted, and the person at the PC is not interrupted. It takes 2 to 6 minutes. Trading PCs are repaired only after the market closes.'

export const repairHelperApi = {
  /** devices.manage + remote.control, "confirm it's you". Returns the control job. */
  start: (deviceId: number) => apiPost<{ id: number }>(`/devices/${deviceId}/agent/repair-helper`),
}

/** Who sees the button: an approved Windows PC with remote control linked, devices.manage + remote.control. */
export function canRepairHelper(d: DeviceDetail, can: (p: Permission) => boolean): boolean {
  if (isLinux(d) || d.view_only || d.state !== 'approved') return false
  if (!d.remote?.mesh_node_id) return false
  return can('devices.manage') && can('remote.control')
}
