// Phase 2 view: disk health (req 28). Physical disk health, predictive failure and wear from the agent.
import { useQuery } from '@tanstack/react-query'
import { apiGet } from './api'
import type { StatusKind } from './status'

export type DiskHealthState = 'ok' | 'warning' | 'critical' | 'unknown'

export interface Disk {
  model: string | null
  serial: string | null
  size_gb: number | null
  media: string | null
  health: string // healthy | warning | unhealthy | unknown (as Windows reports it; SMART on a Linux device)
  state: DiskHealthState
  temperature_c: number | null
  wear_pct: number | null
  power_on_hours: number | null
  reasons: string[]
}

export interface DeviceDiskHealth {
  device_id: number
  state: DiskHealthState
  has_data: boolean
  needs_agent: boolean
  disks: Disk[]
}

export interface FleetDisk {
  device_id: number
  hostname: string
  user_name?: string | null
  branch_name: string | null
  room_name: string | null
  state: DiskHealthState
  disks: Disk[]
  reasons: string[]
}

export interface FleetDiskHealth {
  as_of: string
  totals: { devices: number; warning: number; critical: number; needs_agent: number }
  items: FleetDisk[]
}

export const diskStatusKind: Record<DiskHealthState, StatusKind> = {
  ok: 'ok',
  warning: 'warn',
  critical: 'crit',
  unknown: 'unknown',
}

export const diskStateLabel: Record<DiskHealthState, string> = {
  ok: 'Healthy',
  warning: 'Warning',
  critical: 'Needs attention',
  unknown: 'Not reported',
}

/** "465 GB · SSD" style line for a disk. */
export function diskSummary(d: Disk): string {
  const parts: string[] = []
  if (d.model) parts.push(d.model)
  if (d.size_gb) parts.push(`${Math.round(d.size_gb)} GB`)
  if (d.media && d.media !== 'unknown') parts.push(d.media.toUpperCase())
  return parts.join(' · ')
}

/** Devices that need attention (warning + critical) in the fleet totals. */
export function attentionCount(t: FleetDiskHealth['totals']): number {
  return t.warning + t.critical
}

export const diskHealthApi = {
  device: (deviceId: number) => apiGet<DeviceDiskHealth>(`/devices/${deviceId}/disk-health`),
  fleet: () => apiGet<FleetDiskHealth>('/disk-health'),
}

export const useDeviceDiskHealth = (deviceId: number, enabled = true) =>
  useQuery({
    queryKey: ['disk-health', deviceId],
    queryFn: () => diskHealthApi.device(deviceId),
    enabled,
    staleTime: 60_000,
  })

export const useFleetDiskHealth = () =>
  useQuery({ queryKey: ['disk-health-fleet'], queryFn: diskHealthApi.fleet, refetchInterval: 60_000, staleTime: 30_000 })
