// The Alerts tab: types, API calls, hooks and the small display rules (app/alerts.py, routers/alerts.py).
import { useQuery } from '@tanstack/react-query'
import { apiGet, apiPost, apiPut } from '@/lib/api'
import { absoluteTime } from '@/lib/format'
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
  user_name?: string | null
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

/** One rule of the "Orbit health" group with its open + acknowledged count (the Overview card, request 117). */
export interface HealthRule {
  rule: string
  label: string
  count: number
  severity: AlertSeverity | null
  enabled: boolean
}

export interface AlertHealth {
  total: number
  rules: HealthRule[]
}

/** The Rules group the Overview's "Orbit health" card opens on the Alerts tab (`/alerts?group=…`). */
export const HEALTH_GROUP = 'Orbit health'
export const HEALTH_LINK = `/alerts?group=${encodeURIComponent(HEALTH_GROUP)}`

/** The four questions the card always answers (request 117); the group's other rules show only when they have alerts. */
const MAIN_HEALTH_RULES = ['health.monitoring_missing', 'pc.remote_link', 'health.updater_silent', 'health.update_failed']

/** The card's rows: the main rules (when switched on), then any other rule of the group that has alerts. */
export function healthRows(rules: HealthRule[]): HealthRule[] {
  const main = MAIN_HEALTH_RULES.map((id) => rules.find((r) => r.rule === id)).filter((r): r is HealthRule => !!r && r.enabled)
  const others = rules.filter((r) => !MAIN_HEALTH_RULES.includes(r.rule) && r.count > 0)
  return [...main, ...others]
}

export interface AlertQuery {
  status: AlertStatus
  severity?: AlertSeverity
  /** A Rules group, e.g. "Orbit health". */
  group?: string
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

/** Detail keys that are plumbing, not for people: ids, signal codes and Orbit's own bookkeeping. */
const HIDDEN_DETAIL = /^_|(^|_)ids?$|^signals?$|^vid$|^pid$/
const DETAIL_LABEL: Record<string, string> = {
  confidence: 'Confidence',
  size_bytes: 'Size',
  reasons: 'Reasons',
  mgmt_ip: 'Management IP',
  pcs: 'PCs',
  user: 'User',
  minutes: 'Minutes asked',
  class: 'Kind',
  what: 'What',
  setting: 'Restriction',
}
const ISO_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/

function detailValue(k: string, v: unknown): string {
  if (typeof v === 'string' && ISO_RE.test(v)) return absoluteTime(v) // times in India time, like the rest of Orbit
  if (k === 'size_bytes' && typeof v === 'number') {
    return v >= 1024 ** 3 ? `${(v / 1024 ** 3).toFixed(1)} GB` : v >= 1024 ** 2 ? `${(v / 1024 ** 2).toFixed(1)} MB` : `${Math.round(v / 1024)} KB`
  }
  return detailText(v)
}

/** The detail entries worth showing: plain labels, no ids or codes, no empty values. */
export function detailEntries(detail: Record<string, unknown>): [string, string][] {
  return Object.entries(detail)
    .filter(([k, v]) => !HIDDEN_DETAIL.test(k) && v !== null && v !== undefined && v !== '' && !(Array.isArray(v) && v.length === 0))
    .map(([k, v]) => [DETAIL_LABEL[k] ?? detailLabel(k), detailValue(k, v)])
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
  health: () => apiGet<AlertHealth>('/alerts/health'),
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

/** The Overview's "Orbit health" card; only asked when the user may see alerts. */
export const useAlertHealth = (enabled = true) =>
  useQuery({ queryKey: ['alerts-health'], queryFn: alertsApi.health, enabled, refetchInterval: 60_000, staleTime: 30_000 })

export const useAlerts = (q: AlertQuery) =>
  useQuery({ queryKey: ['alerts', q], queryFn: () => alertsApi.list(q), refetchInterval: 30_000, staleTime: 15_000 })

export const useAlertRules = (enabled: boolean) =>
  useQuery({ queryKey: ['alert-rules'], queryFn: alertsApi.rules, enabled })
