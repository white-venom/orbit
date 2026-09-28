// React Query hooks for the data-usage API (lib/data-usage.ts). Numbers change every 5-15 minutes on the server,
// so a slower refresh than the live pages is enough.
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { api } from './api'
import { RANGE_LABEL, type SiteRange, type UsageRange } from './data-usage'

// A range switch keeps showing the previous numbers until the new ones arrive (no skeleton flash, open parts stay open).
const SLOW = { refetchInterval: 60_000, staleTime: 30_000, placeholderData: keepPreviousData } as const

export const useDeviceDataUsage = (id: number, range: UsageRange) =>
  useQuery({ queryKey: ['data-usage', id, range], queryFn: () => api.deviceDataUsage(id, range), ...SLOW })
export const useDeviceSites = (id: number, range: SiteRange) =>
  useQuery({ queryKey: ['device-sites', id, range], queryFn: () => api.deviceSites(id, range), ...SLOW })
export const useFleetSites = (range: SiteRange, limit = 25) =>
  useQuery({ queryKey: ['sites', range, limit], queryFn: () => api.fleetSites(range, limit), ...SLOW })
export const useTopDataUsers = (range: SiteRange, kind: 'pcs' | 'all', limit: number) =>
  useQuery({ queryKey: ['top-data-users', range, kind, limit], queryFn: () => api.topDataUsers({ range, kind, limit }), ...SLOW })

export const SITE_RANGES: { value: SiteRange; label: string }[] = (['today', '7d', '30d'] as const).map((v) => ({
  value: v,
  label: RANGE_LABEL[v],
}))
