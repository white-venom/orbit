// The Alerts tab: types, API calls, hooks and the small display rules (app/alerts.py, routers/alerts.py).
import { useQuery } from '@tanstack/react-query'
import { apiGet, apiPost, apiPut } from '@/lib/api'
import type { StatusKind } from '@/lib/status'

export type AlertSeverity = 'critical' | 'warning' | 'info'
export type AlertStatus = 'open' | 'acked' | 'resolved'

export interface AlertItem {
  id: number
  rule: string
  rule_label: string
  severity: AlertSeverity
  status: AlertStatus
  key: string
  title: string
  summary: string | null
  device_id: number | null
  device_name: string | null
  room_id: number | null
  branch_id: number | null
  line_id: number | null
  firewall_id: number | null
  detail: Record<string, unknown>
  first_at: string
  last_at: string
  count: number
  acked_at: string | null
  acked_by: string | null
  ack_note: string | null
  resolved_at: string | null
  resolved_by: string | null
  resolve_reason: string | null
  muted_until: string | null
}

export interface AlertList {
  total: number
  items: AlertItem[]
}

export interface AlertSummary {
  critical: number
  warning: number
  info: number
  resolved_today: number
  badge: number
}

export interface AlertRule {
  id: string
  label: string
  group: string
  default_severity: AlertSeverity
  severity: AlertSeverity
  enabled: boolean
}

export interface AlertQuery {
  status: AlertStatus
  severity?: AlertSeverity
  q?: string
  limit?: number
  offset?: number
}

export const severityKind: Record<AlertSeverity, StatusKind> = { critical: 'crit', warning: 'warn', info: 'info' }
export const severityLabel: Record<AlertSeverity, string> = { critical: 'Critical', warning: 'Warning', info: 'Info' }

/** The "Open" tab shows only open ones, "Acknowledged" the acked ones (the API takes one status per call here). */
export const TABS: { value: AlertStatus; label: string }[] = [
  { value: 'open', label: 'Open' },
  { value: 'acked', label: 'Acknowledged' },
  { value: 'resolved', label: 'Resolved' },
]

/** A detail value as short text: lists joined, objects as JSON, empty as a dash. */
export function detailText(v: unknown): string {
  if (v === null || v === undefined || v === '') return '—'
  if (Array.isArray(v)) return v.map(detailText).join(', ')
  if (typeof v === 'object') return JSON.stringify(v)
  if (typeof v === 'boolean') return v ? 'yes' : 'no'
  return String(v)
}

/** "size_bytes" -> "Size bytes". */
export function detailLabel(k: string): string {
  const s = k.replace(/_/g, ' ').trim()
  return s ? s[0].toUpperCase() + s.slice(1) : k
}

/** The detail entries worth showing: no empty values. */
export function detailEntries(detail: Record<string, unknown>): [string, string][] {
  return Object.entries(detail)
    .filter(([, v]) => v !== null && v !== undefined && v !== '' && !(Array.isArray(v) && v.length === 0))
    .map(([k, v]) => [detailLabel(k), detailText(v)])
}

export function isMuted(a: AlertItem, now: number = Date.now()): boolean {
  return !!a.muted_until && Date.parse(a.muted_until) > now
}

/** Rules grouped for the Rules dialog, in the order the server sends them. */
export function groupRules(rules: AlertRule[]): [string, AlertRule[]][] {
  const out = new Map<string, AlertRule[]>()
  for (const r of rules) out.set(r.group, [...(out.get(r.group) ?? []), r])
  return [...out.entries()]
}

export const alertsApi = {
  list: (q: AlertQuery) => apiGet<AlertList>('/alerts', { ...q }),
  summary: () => apiGet<AlertSummary>('/alerts/summary'),
  rules: () => apiGet<AlertRule[]>('/alerts/rules'),
  saveRules: (rules: Record<string, { enabled?: boolean; severity?: AlertSeverity }>) =>
    apiPut<AlertRule[]>('/alerts/rules', { rules }),
  ack: (id: number, note?: string) => apiPost<AlertItem>(`/alerts/${id}/ack`, { note: note || null }),
  resolve: (id: number, note?: string) => apiPost<AlertItem>(`/alerts/${id}/resolve`, { note: note || null }),
  mute: (id: number, hours: number) => apiPost<AlertItem>(`/alerts/${id}/mute`, { hours }),
  bulk: (ids: number[], action: 'ack' | 'resolve') => apiPost<{ changed: number }>('/alerts/bulk', { ids, action }),
}

/** The nav badge: open critical + warning. Polled slowly; only asked when the user may see alerts. */
export const useAlertSummary = (enabled = true) =>
  useQuery({ queryKey: ['alerts-summary'], queryFn: alertsApi.summary, enabled, refetchInterval: 30_000, staleTime: 15_000 })

export const useAlerts = (q: AlertQuery) =>
  useQuery({ queryKey: ['alerts', q], queryFn: () => alertsApi.list(q), refetchInterval: 30_000, staleTime: 15_000 })

export const useAlertRules = (enabled: boolean) =>
  useQuery({ queryKey: ['alert-rules'], queryFn: alertsApi.rules, enabled })
