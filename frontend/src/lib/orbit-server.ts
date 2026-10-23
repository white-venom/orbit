// The Overview's "Orbit server" card (request 148; GET /api/overview/orbit-server, super admins; backend
// app/orbit_server.py): the Orbit VM's CPU, RAM and disk, the database sizes and the free space on the drives of the
// PC that runs Orbit. The levels are decided by the server (amber / red).
import { useQuery } from '@tanstack/react-query'
import { apiGet } from '@/lib/api'

export type ServerLevel = 'ok' | 'amber' | 'red' | 'unknown'

export interface OrbitServerInfo {
  as_of: string
  level: ServerLevel
  vm: {
    cpu_percent: number | null
    cpus: number | null
    ram_used_gb: number | null
    ram_total_gb: number | null
    ram_percent: number | null
    disk_used_gb: number | null
    disk_total_gb: number | null
    disk_free_percent: number | null
    cpu_level: ServerLevel
    ram_level: ServerLevel
    disk_level: ServerLevel
  }
  /** The Zabbix database is missing when the Orbit database role may not read its size. */
  databases: { name: string; size_mb: number }[]
  host: {
    device_id: number | null
    hostname: string | null
    drives: { name: string; free_gb: number; total_gb: number; level: ServerLevel }[]
  }
}

export const useOrbitServer = (enabled = true) =>
  useQuery({
    queryKey: ['orbit-server'],
    queryFn: () => apiGet<OrbitServerInfo>('/overview/orbit-server'),
    enabled,
    refetchInterval: 60_000,
    staleTime: 30_000,
  })

/** "1.9 GB", "96 GB", "21 MB", "1.0 GB" (a size given in GB or in MB). */
export function sizeText(value: number, unit: 'GB' | 'MB'): string {
  const gb = unit === 'MB' ? value / 1024 : value
  if (unit === 'MB' && value < 1024) return `${value < 10 ? value.toFixed(1) : Math.round(value)} MB`
  return `${gb < 10 ? gb.toFixed(1) : Math.round(gb)} GB`
}

/** The share of a bar that is filled (0 to 100). */
export function usedShare(used: number | null, total: number | null): number {
  if (used === null || !total || total <= 0) return 0
  return Math.max(0, Math.min(100, (used / total) * 100))
}

export const levelWord: Record<ServerLevel, string> = {
  ok: 'OK',
  amber: 'Getting full',
  red: 'Almost full',
  unknown: 'No data',
}
