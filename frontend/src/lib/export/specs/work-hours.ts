// Reports -> Work hours: a summary per user and the daily rows (needs reports.work_hours).
import { activeShare, dayLabel, getWorkHours, hoursText, istClock, periodLabel, type ReportFilters, type WorkHours, type WorkRow, type WorkUser } from '@/lib/reports'
import { defineSpec, list, num, section, text, where } from '../fields'
import { istDate } from '../model'
import type { FilterValues } from '../types'

export function reportFilters(f: FilterValues): ReportFilters {
  const today = istDate()
  const id = (v: string | undefined) => (v && Number.isInteger(Number(v)) && Number(v) > 0 ? Number(v) : null)
  const from = f.from || today
  return { from, to: f.to || from, branchId: id(f.branch), roomId: id(f.room), username: f.user ?? '' }
}

export const spec = defineSpec<WorkHours>({
  page: 'work-hours',
  title: 'Work hours',
  subtitleFrom: (d) => periodLabel(d.start, d.end),
  filters: [
    { key: 'from', label: 'From', type: 'date', default: istDate() },
    { key: 'to', label: 'To', type: 'date', default: istDate() },
    { key: 'branch', label: 'Branch', type: 'branch' },
    { key: 'room', label: 'Room', type: 'room' },
    { key: 'user', label: 'User', type: 'text', placeholder: 'Windows user name' },
  ],
  load: ({ filters }) => getWorkHours(reportFilters(filters)),
  sections: [
    section<WorkHours, WorkUser>({
      key: 'users',
      title: 'Summary per user',
      perm: 'reports.work_hours',
      rows: (d) => d.users,
      fields: [
        text('user', 'User', (u) => u.username),
        num('days', 'Days present', (u) => u.days_present),
        text('start', 'Average start', (u) => u.avg_start, { align: 'right', width: 'narrow' }),
        text('end', 'Average end', (u) => u.avg_end, { align: 'right', width: 'narrow' }),
        text('active', 'Active', (u) => hoursText(u.active_seconds), { align: 'right', width: 'narrow' }),
        text('idle', 'Idle', (u) => hoursText(u.idle_seconds), { align: 'right', width: 'narrow' }),
        text('avg', 'Active a day', (u) => hoursText(u.avg_active_seconds), { align: 'right', width: 'narrow' }),
        text('pcs', 'PCs', (u) => list(u.pcs), { optional: true, width: 'wide' }),
      ],
      empty: 'No activity in this period.',
    }),
    section<WorkHours, WorkRow>({
      key: 'days',
      title: 'Each day',
      description: 'One row per user, PC and day.',
      perm: 'reports.work_hours',
      rows: (d) => d.rows,
      note: (d) => (d.truncated ? `The first ${d.rows.length} of ${d.total_rows} rows. Narrow the dates or filters to see the rest.` : null),
      total: (d) => d.total_rows,
      fields: [
        text('day', 'Day', (r) => dayLabel(r.day)),
        text('user', 'User', (r) => r.username),
        text('pc', 'PC', (r) => r.hostname, { width: 'wide' }),
        text('alias', 'Alias', (r) => r.alias, { optional: true }),
        text('where', 'Branch › Room', (r) => where(r.branch_name, r.room_name) ?? 'No room yet', { optional: true, width: 'wide' }),
        text('first', 'First activity', (r) => istClock(r.first_active_at), { align: 'right', width: 'narrow' }),
        text('last', 'Last activity', (r) => istClock(r.last_active_at), { align: 'right', width: 'narrow' }),
        text('active', 'Active', (r) => hoursText(r.active_seconds), { align: 'right', width: 'narrow' }),
        text('idle', 'Idle', (r) => hoursText(r.idle_seconds), { align: 'right', width: 'narrow' }),
        text('share', 'Active share', (r) => {
          const s = activeShare(r.active_seconds, r.idle_seconds)
          return s === null ? null : `${s}%`
        }, { optional: true, align: 'right', width: 'narrow' }),
      ],
      empty: 'No activity in this period.',
    }),
  ],
})