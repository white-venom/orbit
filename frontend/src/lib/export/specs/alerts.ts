// Alerts: the list of the chosen tab (open, acknowledged or resolved), and the alert rules for super admins.
import {
  alertsApi,
  detailEntries,
  isMuted,
  severityKind,
  severityLabel,
  TABS,
  type AlertItem,
  type AlertRule,
  type AlertSeverity,
  type AlertStatus,
} from '@/lib/alerts'
import { custom, defineSpec, num, section, text, time, yesNo } from '../fields'
import { cutNote, fetchAllPages } from '../model'

interface AlertsData {
  items: AlertItem[]
  total: number
  rules: AlertRule[] | null
}

const STATUS_LABEL: Record<AlertStatus, string> = { open: 'Open', acked: 'Acknowledged', resolved: 'Resolved' }

export const spec = defineSpec<AlertsData>({
  page: 'alerts',
  title: 'Alerts',
  filters: [
    { key: 'status', label: 'Show', type: 'select', options: TABS.map((t) => ({ value: t.value, label: t.label })), default: 'open' },
    {
      key: 'severity',
      label: 'Severity',
      type: 'select',
      options: (['critical', 'warning', 'info'] as AlertSeverity[]).map((s) => ({ value: s, label: severityLabel[s] })),
      allLabel: 'All severities',
    },
    { key: 'q', label: 'Search', type: 'text', placeholder: 'Title or device' },
  ],
  load: async ({ filters, signal, progress, rights }) => {
    const status = (filters.status || 'open') as AlertStatus
    const severity = (filters.severity || undefined) as AlertSeverity | undefined
    const [list, rules] = await Promise.all([
      fetchAllPages((offset, limit) => alertsApi.list({ status, severity, q: filters.q?.trim() || undefined, limit, offset }), {
        signal,
        pageSize: 200,
        onProgress: (n, total) => progress(`Loading alerts: ${n} of ${total}`),
      }),
      // The rules are a super admin's (the API refuses everyone else): not asked for otherwise.
      rights.isSuperAdmin ? alertsApi.rules().catch(() => null) : Promise.resolve(null),
    ])
    return { items: list.items, total: list.total, rules }
  },
  sections: [
    section<AlertsData, AlertItem>({
      key: 'alerts',
      title: 'Alerts',
      description: 'One row per alert in the chosen list, newest first.',
      rows: (d) => d.items,
      note: (d) => cutNote(d.items.length, d.total, 'alerts', 'newest', 'Pick one status or severity to export the rest.'),
      total: (d) => d.total,
      fields: [
        custom<AlertItem>('severity', 'Severity', (a) => ({ status: severityKind[a.severity], text: severityLabel[a.severity] }), { width: 'narrow' }),
        text<AlertItem>('title', 'Alert', (a) => a.title, { width: 'wide' }),
        text<AlertItem>('summary', 'What happened', (a) => a.summary, { width: 'wide' }),
        text<AlertItem>('device', 'Device', (a) => a.device_name),
        text<AlertItem>('user', 'User', (a) => a.user_name, { optional: true }),
        text<AlertItem>('rule', 'Alert type', (a) => a.rule_label, { optional: true }),
        text<AlertItem>('status', 'Status', (a) => STATUS_LABEL[a.status], { width: 'narrow' }),
        num<AlertItem>('count', 'Times', (a) => a.count),
        time<AlertItem>('first', 'First seen', (a) => a.first_at, { optional: true }),
        time<AlertItem>('last', 'Last seen', (a) => a.last_at),
        yesNo<AlertItem>('muted', 'Muted', (a) => (isMuted(a) ? true : null), { optional: true }),
        text<AlertItem>('acked_by', 'Acknowledged by', (a) => a.acked_by, { optional: true }),
        text<AlertItem>('ack_note', 'Acknowledge note', (a) => a.ack_note, { optional: true, width: 'wide' }),
        text<AlertItem>('resolved_by', 'Resolved by', (a) => a.resolved_by, { optional: true }),
        text<AlertItem>('resolve_reason', 'Resolve note', (a) => a.resolve_reason, { optional: true, width: 'wide' }),
        text<AlertItem>(
          'detail',
          'Details',
          (a) =>
            detailEntries(a.detail)
              .map(([k, v]) => `${k}: ${v}`)
              .join('; ') || null,
          { optional: true, width: 'wide' },
        ),
      ],
      empty: 'No alerts in this list.',
    }),
    section<AlertsData, AlertRule>({
      key: 'rules',
      title: 'Alert rules',
      description: 'Which alert types are on, and how serious each is.',
      optional: true,
      superOnly: true,
      when: (d) => d.rules !== null,
      rows: (d) => d.rules ?? [],
      fields: [
        text<AlertRule>('group', 'Group', (r) => r.group),
        text<AlertRule>('label', 'Alert type', (r) => r.label, { width: 'wide' }),
        yesNo<AlertRule>('enabled', 'On', (r) => r.enabled),
        custom<AlertRule>('severity', 'Severity', (r) => ({ status: severityKind[r.severity], text: severityLabel[r.severity] }), { width: 'narrow' }),
      ],
    }),
  ],
})
