// Reports -> Copy-paste: what was copied on each PC and which files went to USB drives (needs reports.clipboard).
import { api } from '@/lib/api'
import { CLIP_MAX_DAYS, getClipboardReport, KIND_LABELS, KIND_ORDER, sizeText, type ClipboardReport, type ClipRow } from '@/lib/clipboard'
import { dayLabel, periodLabel, rangeError } from '@/lib/reports'
import { defineSpec, num, section, text, time, where } from '../fields'
import { cutNote, istDate } from '../model'
import { reportFilters } from './work-hours'

type Day = ClipboardReport['per_day'][number]
type TopUser = ClipboardReport['top_users'][number]
type TopApp = ClipboardReport['top_apps'][number]

export const spec = defineSpec<ClipboardReport>({
  page: 'copy-paste',
  title: 'Copy-paste',
  subtitleFrom: (d) => periodLabel(d.start, d.end),
  filters: [
    { key: 'from', label: 'From', type: 'date', default: istDate() },
    { key: 'to', label: 'To', type: 'date', default: istDate() },
    { key: 'branch', label: 'Branch', type: 'branch' },
    { key: 'room', label: 'Room', type: 'room' },
    { key: 'user', label: 'User', type: 'text', placeholder: 'Windows user name' },
    {
      key: 'device',
      label: 'PC',
      type: 'select',
      allLabel: 'All PCs',
      options: [],
      loadOptions: async () =>
        (await api.devices({ limit: 500 })).items
          .map((d) => ({ value: String(d.id), label: d.hostname }))
          .sort((a, b) => a.label.localeCompare(b.label)),
    },
    { key: 'kind', label: 'Type', type: 'select', allLabel: 'All types', options: KIND_ORDER.map((k) => ({ value: k, label: KIND_LABELS[k] })) },
  ],
  load: async ({ filters }) => {
    const f = reportFilters(filters)
    const bad = rangeError(f.from, f.to, CLIP_MAX_DAYS)
    if (bad) throw new Error(bad)
    const device = Number(filters.device)
    const kind = KIND_ORDER.find((k) => k === filters.kind) ?? ''
    return getClipboardReport({ ...f, deviceId: Number.isInteger(device) && device > 0 ? device : null, kind })
  },
  sections: [
    section<ClipboardReport, ClipboardReport>({
      key: 'summary',
      title: 'Summary',
      kind: 'details',
      perm: 'reports.clipboard',
      rows: (d) => [d],
      fields: [
        num('copies', 'Copies', (d) => d.summary.copies),
        num('usb', 'Files to USB', (d) => d.summary.usb_files),
        num('pcs', 'PCs', (d) => d.summary.pcs),
        num('users', 'Users', (d) => d.summary.users),
        num('excluded', 'Hidden (password manager)', (d) => d.summary.excluded),
        num('throttled', 'Over the limit', (d) => d.summary.throttled),
      ],
    }),
    section<ClipboardReport, Day>({
      key: 'per_day',
      title: 'Per day',
      perm: 'reports.clipboard',
      optional: true,
      rows: (d) => d.per_day,
      fields: [text('day', 'Day', (r) => dayLabel(r.day)), num('copies', 'Copies', (r) => r.copies), num('usb', 'Files to USB', (r) => r.usb_files)],
      empty: 'No days in this period.',
    }),
    section<ClipboardReport, TopUser>({
      key: 'top_users',
      title: 'Top users',
      perm: 'reports.clipboard',
      rows: (d) => d.top_users,
      fields: [text('user', 'User', (u) => u.username), num('copies', 'Copies', (u) => u.copies), num('usb', 'Files to USB', (u) => u.usb_files)],
      empty: 'No users in this period.',
    }),
    section<ClipboardReport, TopApp>({
      key: 'top_apps',
      title: 'Top apps',
      perm: 'reports.clipboard',
      rows: (d) => d.top_apps,
      fields: [text('app', 'App', (a) => a.app, { width: 'wide' }), num('copies', 'Copies', (a) => a.copies)],
      empty: 'No apps in this period.',
    }),
    section<ClipboardReport, ClipRow>({
      key: 'copies',
      title: 'Copies',
      description: 'Each copy and each file copied to a USB drive. The copied text itself is never printed.',
      perm: 'reports.clipboard',
      rows: (d) => d.items,
      note: (d) => (d.truncated ? cutNote(d.items.length, d.total_rows, 'copies', 'newest', 'Pick shorter dates, one user or one PC to export the rest.') : null),
      total: (d) => d.total_rows,
      fields: [
        time('time', 'Time', (r) => r.at),
        text('user', 'User', (r) => r.username),
        text('pc', 'PC', (r) => r.hostname, { width: 'wide' }),
        text('where', 'Branch › Room', (r) => where(r.branch_name, r.room_name) ?? 'No room yet', { optional: true, width: 'wide' }),
        text('app', 'App', (r) => r.app),
        text('type', 'Type', (r) => KIND_LABELS[r.kind]),
        text('size', 'Size', (r) => sizeText(r), { width: 'wide' }),
      ],
      empty: 'No copies recorded in this period.',
    }),
  ],
})