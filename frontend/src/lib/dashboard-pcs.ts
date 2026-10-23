// Dashboard PCs (request 152; backend app/dashboard_pcs.py, routers/dashboard_ready.py): Windows PCs whose users open
// the Orbit dashboard. On: Orbit adds the Orbit names to the PC's hosts file and trusts the Orbit certificate, through
// remote control (retried while the PC is off). Off: the certificate is taken off again; the names stay.
import { apiGet, apiPost, apiPut } from './api'
import { isLinux } from './status'
import type { StatusView } from './status'
import type { DeviceDetail, Permission } from './types'

export type DashboardPcState = 'waiting' | 'ready' | 'failed' | 'off'

export interface DashboardPc {
  on: boolean
  state: DashboardPcState
  detail: string | null
  for_username: string | null
  set_by: string | null
  set_at: string | null
  tried_at: string | null
  done_at: string | null
}

export interface DashboardPcRow extends DashboardPc {
  device_id: number
  hostname: string
  primary_ip: string | null
}

export interface DashboardPcCandidate {
  id: number
  hostname: string
  primary_ip: string | null
  on: boolean
}

export const DASHBOARD_PCS_PATH = '/admin/dashboard-pcs'

export const DASHBOARD_PC_TEXT =
  'Lets someone use the Orbit dashboard on this PC: adds the Orbit names and trusts the Orbit certificate. Nothing else changes. Use it only on PCs of people who open the dashboard.'

export const dashboardPcApi = {
  get: (deviceId: number) => apiGet<DashboardPc>(`/devices/${deviceId}/dashboard-pc`),
  /** devices.manage + remote.control, "confirm it's you". The first try runs at once. */
  set: (deviceId: number, on: boolean) => apiPut<DashboardPc>(`/devices/${deviceId}/dashboard-pc`, { on }),
  list: () => apiGet<DashboardPcRow[]>('/admin/dashboard-pcs'),
  candidates: (q = '', forUserId?: number) =>
    apiGet<DashboardPcCandidate[]>('/admin/dashboard-pcs/candidates', forUserId ? { q, for_user_id: forUserId } : { q }),
  /** Super admin, "confirm it's you" once per save. The tries run right after. */
  bulk: (deviceIds: number[], on: boolean, forUserId?: number | null) =>
    apiPost<{ changed: number; skipped: string[] }>('/admin/dashboard-pcs', {
      device_ids: deviceIds,
      on,
      for_user_id: forUserId ?? null,
    }),
}

/** The device page shows the switch for an approved Windows PC with remote control. */
export function showsDashboardPc(d: DeviceDetail): boolean {
  return !isLinux(d) && d.state === 'approved' && !!d.remote?.mesh_node_id
}

export function canSetDashboardPc(d: DeviceDetail, can: (p: Permission) => boolean): boolean {
  return showsDashboardPc(d) && !d.view_only && can('devices.manage') && can('remote.control')
}

export function dashboardPcStatus(p: Pick<DashboardPc, 'on' | 'state'>): StatusView {
  if (p.state === 'ready') return { kind: 'ok', label: 'Ready' }
  if (p.state === 'failed') return { kind: 'crit', label: 'Failed' }
  if (p.state === 'waiting') return { kind: 'warn', label: p.on ? 'Waiting' : 'Turning off' }
  return { kind: 'unknown', label: 'Off' }
}
