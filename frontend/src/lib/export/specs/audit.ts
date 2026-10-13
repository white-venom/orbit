// Audit log: who did what and when (needs "See the audit log"; the page and the API check it too).
import { api } from '@/lib/api'
import { auditActionLabel, auditTarget, auditValue } from '@/lib/audit'
import type { AuditEntry } from '@/lib/types'
import { defineSpec, mono, section, text, time } from '../fields'
import { cutNote, fetchAllPages, istDayEnd, istDayStart } from '../model'

interface AuditData {
  items: AuditEntry[]
  total: number
}

export const spec = defineSpec<AuditData>({
  page: 'audit',
  title: 'Audit log',
  filters: [
    { key: 'action', label: 'Action contains', type: 'text', placeholder: 'login, approve, device…' },
    { key: 'from', label: 'From', type: 'date' },
    { key: 'to', label: 'To', type: 'date' },
  ],
  load: ({ filters, signal, progress }) =>
    fetchAllPages(
      (offset, limit) => api.audit({ action: filters.action, from: istDayStart(filters.from), to: istDayEnd(filters.to), limit, offset }),
      { signal, onProgress: (n, total) => progress(`Loading entries: ${n} of ${total}`) },
    ),
  sections: [
    section<AuditData, AuditEntry>({
      key: 'entries',
      title: 'Audit entries',
      perm: 'audit.view',
      rows: (d) => d.items,
      note: (d) => cutNote(d.items.length, d.total, 'entries', 'newest', 'Narrow the dates or the action to export the rest.'),
      total: (d) => d.total,
      fields: [
        time('at', 'Time', (e) => e.at),
        text('user', 'User', (e) => e.username || 'Unknown'),
        text('action', 'Action', (e) => auditActionLabel(e.action), { width: 'wide' }),
        mono('key', 'Action key', (e) => e.action, { optional: true }),
        text('target', 'Target', (e) => auditTarget(e)?.text ?? null, { width: 'wide' }),
        text(
          'detail',
          'Detail',
          (e) =>
            Object.entries(e.detail ?? {})
              .map(([k, v]) => `${k.replace(/_/g, ' ')}: ${auditValue(v)}`)
              .join('; ') || null,
          { width: 'wide' },
        ),
        mono('ip', 'From IP', (e) => e.ip),
      ],
      empty: 'No audit entries match these filters.',
    }),
  ],
})
