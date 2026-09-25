import { useQuery } from '@tanstack/react-query'
import { api } from './api'
import type { MetricKey, MetricRange } from './types'

// Live data refreshes every 30 s; the backend/Zabbix collect every 60 s.
const LIVE = { refetchInterval: 30_000, staleTime: 15_000 } as const
type Q = Record<string, string | number | boolean | null | undefined>

export const useOverview = () => useQuery({ queryKey: ['overview'], queryFn: api.overview, ...LIVE })
export const useTree = () => useQuery({ queryKey: ['tree'], queryFn: api.tree, ...LIVE })
export const useDevices = (q: Q) => useQuery({ queryKey: ['devices', q], queryFn: () => api.devices(q), ...LIVE })
export const useDevice = (id: number) => useQuery({ queryKey: ['device', id], queryFn: () => api.device(id), ...LIVE })
export const useDeviceMetrics = (id: number, metric: MetricKey, range: MetricRange) =>
  useQuery({ queryKey: ['device-metrics', id, metric, range], queryFn: () => api.deviceMetrics(id, metric, range), ...LIVE })
export const usePending = (enabled = true) => useQuery({ queryKey: ['pending'], queryFn: api.pending, enabled, ...LIVE })
export const useRdpSessions = (q: Q) => useQuery({ queryKey: ['rdp-sessions', q], queryFn: () => api.rdpSessions(q), ...LIVE })
export const useRdpHistory = (q: Q) => useQuery({ queryKey: ['rdp-history', q], queryFn: () => api.rdpHistory(q) })
export const useRdpServers = () => useQuery({ queryKey: ['rdp-servers'], queryFn: api.rdpServers, ...LIVE })
// Agents send logon events every 5 min, so a slower refresh is enough.
export const useLogons = (q: Q) =>
  useQuery({ queryKey: ['logons', q], queryFn: () => api.logons(q), refetchInterval: 60_000, staleTime: 30_000 })
export const useLines = () => useQuery({ queryKey: ['lines'], queryFn: api.lines, ...LIVE })
export const useLineMetrics = (id: number, metric: MetricKey, range: MetricRange) =>
  useQuery({ queryKey: ['line-metrics', id, metric, range], queryFn: () => api.lineMetrics(id, metric, range), ...LIVE })
export const useFirewalls = () => useQuery({ queryKey: ['firewalls'], queryFn: api.firewalls, ...LIVE })
export const useNetworks = () => useQuery({ queryKey: ['networks'], queryFn: api.networks, ...LIVE })
export const useUsers = () => useQuery({ queryKey: ['users'], queryFn: api.users })
export const usePermissionCatalog = () => useQuery({ queryKey: ['permissions'], queryFn: api.permissions, staleTime: Infinity })
export const useAudit = (q: Q) => useQuery({ queryKey: ['audit', q], queryFn: () => api.audit(q) })
export const useSecurity = () => useQuery({ queryKey: ['security'], queryFn: api.security, ...LIVE })
