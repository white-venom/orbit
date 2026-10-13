// Reports -> App usage: top apps and the top apps of each user (needs reports.app_usage).
import { appName, getAppUsage, hoursText, periodLabel, type AppTotal, type AppUsage, type UserApps } from '@/lib/reports'
import { defineSpec, num, section, text } from '../fields'
import { istDate } from '../model'
import { reportFilters } from './work-hours'

export const spec = defineSpec<AppUsage>({
  page: 'app-usage',
  title: 'App usage',
  subtitleFrom: (d) => periodLabel(d.start, d.end),
  filters: [
    { key: 'from', label: 'From', type: 'date', default: istDate() },
    { key: 'to', label: 'To', type: 'date', default: istDate() },
    { key: 'branch', label: 'Branch', type: 'branch' },
    { key: 'room', label: 'Room', type: 'room' },
    { key: 'user', label: 'User', type: 'text', placeholder: 'Windows user name' },
  ],
  load: ({ filters }) => getAppUsage(reportFilters(filters)),
  sections: [
    section<AppUsage, AppTotal>({
      key: 'apps',
      title: 'Top apps',
      description: 'Time a program was the window in front while the user was active.',
      perm: 'reports.app_usage',
      rows: (d) => d.apps,
      note: (d) => (d.more_apps > 0 ? `${d.more_apps} smaller apps are not listed.` : null),
      fields: [
        text('app', 'App', (a) => appName(a), { width: 'wide' }),
        text('process', 'Process', (a) => a.app, { optional: true }),
        text('time', 'Time', (a) => hoursText(a.seconds), { align: 'right', width: 'narrow' }),
        num('users', 'Users', (a) => a.users),
        num('pcs', 'PCs', (a) => a.pcs),
      ],
      empty: 'No app usage in this period.',
    }),
    section<AppUsage, UserApps>({
      key: 'users',
      title: 'Per user',
      perm: 'reports.app_usage',
      rows: (d) => d.users,
      fields: [
        text('user', 'User', (u) => u.username),
        text('total', 'Time in apps', (u) => hoursText(u.seconds), { align: 'right', width: 'narrow' }),
        text('top', 'Top apps', (u) => u.apps.map((a) => `${appName(a)} ${hoursText(a.seconds)}`).join(', ') || null, { width: 'wide' }),
        num('count', 'Apps', (u) => u.app_count),
      ],
      empty: 'No app usage in this period.',
    }),
  ],
})