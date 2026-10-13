// Login history: who logged in on which PC or server, and when (logons, logoffs, failed logons, locks).
import { api } from '@/lib/api'
import {
  LOGON_EVENT_KINDS,
  LOGON_RANGES,
  logonBadge,
  logonDomain,
  logonEventStatus,
  logonRangeStart,
  logonSource,
  logonTypeLabel,
  type LogonRange,
} from '@/lib/logons'
import type { LogonEvent } from '@/lib/types'
import { defineSpec, mono, section, status, text, time, where } from '../fields'
import { cutNote, fetchAllPages, istDayEnd, istDayStart } from '../model'

interface LoginsData {
  items: LogonEvent[]
  total: number
}

function sourceText(e: LogonEvent): string | null {
  const src = logonSource(e)
  if (src.kind === 'local') return src.text === '—' ? null : src.text
  const name = [src.host, src.ip].filter(Boolean).join(' ')
  if (src.kind === 'session') return name ? `In RDP session from ${name}` : 'In an RDP session'
  return name || null
}

export const spec = defineSpec<LoginsData>({
  page: 'logins',
  title: 'Login history',
  filters: [
    { key: 'username', label: 'User', type: 'text', placeholder: 'Username' },
    {
      key: 'event',
      label: 'Event',
      type: 'select',
      options: LOGON_EVENT_KINDS.map((k) => ({ value: k, label: logonEventStatus[k].label })),
      allLabel: 'All events',
    },
    {
      key: 'range',
      label: 'Period',
      type: 'select',
      options: LOGON_RANGES.map((r) => ({ value: r.value, label: r.label })),
      default: '7d',
    },
    { key: 'from', label: 'From (replaces the period)', type: 'date' },
    { key: 'to', label: 'To', type: 'date' },
  ],
  load: ({ filters, params, signal, progress }) => {
    const custom = !!(filters.from || filters.to)
    const range = (LOGON_RANGES.some((r) => r.value === filters.range) ? filters.range : '7d') as LogonRange
    const from = custom ? istDayStart(filters.from) : logonRangeStart(range)
    const to = custom ? istDayEnd(filters.to) : undefined
    const deviceId = typeof params.device_id === 'number' ? params.device_id : undefined
    return fetchAllPages(
      (offset, limit) => api.logons({ device_id: deviceId, username: filters.username?.trim(), event: filters.event, from, to, limit, offset }),
      { signal, pageSize: 500, onProgress: (n, total) => progress(`Loading logins: ${n} of ${total}`) },
    )
  },
  sections: [
    section<LoginsData, LogonEvent>({
      key: 'logins',
      title: 'Logins',
      description: 'One row per logon event, newest first.',
      rows: (d) => d.items,
      note: (d) => cutNote(d.items.length, d.total, 'events', 'newest', 'Pick a shorter period or one user to export the rest.'),
      total: (d) => d.total,
      fields: [
        time<LogonEvent>('at', 'Time', (e) => e.at),
        text<LogonEvent>('user', 'User', (e) => e.username),
        text<LogonEvent>('domain', 'Domain', (e) => logonDomain(e), { optional: true }),
        status<LogonEvent>('event', 'Event', (e) => logonBadge(e)),
        text<LogonEvent>('pc', 'PC', (e) => e.hostname, { width: 'wide' }),
        text<LogonEvent>('where', 'Branch › Room', (e) => where(e.branch_name, e.room_name) ?? 'No room yet', { width: 'wide' }),
        text<LogonEvent>('type', 'Logon type', (e) => (e.logon_type !== null ? logonTypeLabel(e) : null)),
        text<LogonEvent>('source', 'Source', sourceText, { width: 'wide' }),
        mono<LogonEvent>('ip', 'Source IP', (e) => e.source_ip, { optional: true }),
      ],
      empty: 'No logins match these filters.',
    }),
  ],
})
