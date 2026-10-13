// Power schedules: scheduled shutdown / restart per branch, room or device.
import { absoluteTime } from '@/lib/format'
import { daysLabel, nextRunLabel, powerApi, scheduleActionLabel, targetKindLabel, targetSummary, warnLabel, type PowerSchedule } from '@/lib/power'
import { custom, defineSpec, list, num, section, text, time, yesNo } from '../fields'

export const spec = defineSpec<PowerSchedule[]>({
  page: 'power-schedules',
  title: 'Power schedules',
  load: async () => (await powerApi.schedules()).items,
  sections: [
    section<PowerSchedule[], PowerSchedule>({
      key: 'schedules',
      title: 'Power schedules',
      rows: (d) => d,
      fields: [
        text('name', 'Name', (s) => s.name, { width: 'wide' }),
        text('action', 'Action', (s) => scheduleActionLabel[s.action], { width: 'narrow' }),
        text('days', 'Days', (s) => daysLabel(s.days)),
        text('time', 'Time (India time)', (s) => s.time_ist, { width: 'narrow' }),
        text('devices', 'Devices', (s) => targetSummary(s), { width: 'wide' }),
        text('next', 'Next run', (s) => nextRunLabel(s)),
        text('last', 'Last run', (s) => (s.last_run_at ? `${absoluteTime(s.last_run_at)} (job #${s.last_job_id})` : 'Never')),
        custom('state', 'Status', (s) => (s.enabled ? { status: 'ok', text: 'On' } : { status: 'unknown', text: 'Paused' }), { width: 'narrow' }),
        text('target_kind', 'Applies to', (s) => targetKindLabel(s.target), { optional: true }),
        text('excluded', 'Left out', (s) => list(s.excludes.map((e) => e.name)), { optional: true, width: 'wide' }),
        text('warn', 'Warning before', (s) => warnLabel(s.warn_minutes), { optional: true }),
        yesNo('skip_active', 'Skip PCs in use', (s) => s.skip_if_user_active, { optional: true }),
        text('created_by', 'Created by', (s) => s.created_by || null, { optional: true }),
        time('created', 'Created', (s) => s.created_at, { optional: true }),
        num('id', 'Id', (s) => s.id, { optional: true }),
      ],
      empty: 'No power schedules yet.',
    }),
  ],
})
