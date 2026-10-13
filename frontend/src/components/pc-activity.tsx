// The device page's Activity tab (Phase 2b, agent 0.2.4): work hours and app usage per India day, today first.
// Personal data: per-user work hours need "See work hours per user" (reports.work_hours), per-user apps need "See app
// usage per user" (reports.app_usage); without them the backend sends only each day's totals, without names.
import { useState } from 'react'
import { Clock, Lock } from 'lucide-react'
import type { DeviceDetail } from '@/lib/types'
import {
  ACTIVITY_DAYS,
  activityDayLabel,
  activitySummary,
  topApps,
  useDeviceActivity,
  type ActivityDay,
  type ActivityDays,
  type ActivityUser,
  type AppSeconds,
} from '@/lib/pc-data'
import { activeShare, appName, hoursText, istClock, istToday } from '@/lib/reports'
import { absoluteTime } from '@/lib/format'
import { Card, CardHeader } from '@/components/ui/card'
import { Banner, EmptyState, ErrorState, Skeleton } from '@/components/ui/feedback'
import { useExportFilters } from '@/lib/export/page-filters'

function DaysPicker({ value, onChange }: { value: ActivityDays; onChange: (v: ActivityDays) => void }) {
  return (
    <div role="radiogroup" aria-label="Days shown" className="inline-flex rounded-md border border-border-strong p-0.5">
      {ACTIVITY_DAYS.map((n) => (
        <button
          key={n}
          type="button"
          role="radio"
          aria-checked={value === n}
          onClick={() => onChange(n)}
          className={
            value === n
              ? 'h-6 rounded-sm bg-surface-3 px-2 text-xs font-medium text-text'
              : 'h-6 rounded-sm px-2 text-xs text-muted hover:text-text'
          }
        >
          {n} days
        </button>
      ))}
    </div>
  )
}

/** Active vs idle as one bar; its full width is the longest day in the list, so days compare at a glance. */
function ActiveIdleBar({ active, idle, max }: { active: number; idle: number; max: number }) {
  const scale = max > 0 ? 100 / max : 0
  return (
    <div className="flex h-2 w-full overflow-hidden rounded-sm bg-surface-2" aria-hidden>
      <span className="h-full bg-[var(--chart-1)]" style={{ width: `${active * scale}%` }} />
      <span className="h-full bg-[var(--chart-2)] opacity-40" style={{ width: `${idle * scale}%` }} />
    </div>
  )
}

function Legend() {
  return (
    <span className="flex flex-wrap items-center gap-3 text-xs text-muted">
      <span className="inline-flex items-center gap-1.5">
        <span className="size-2.5 rounded-sm bg-[var(--chart-1)]" aria-hidden /> Active
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="size-2.5 rounded-sm bg-[var(--chart-2)] opacity-40" aria-hidden /> Idle
      </span>
    </span>
  )
}

function AppChips({ apps, label }: { apps: AppSeconds[]; label: string }) {
  if (apps.length === 0) return null
  return (
    <ul className="flex flex-wrap gap-1.5" aria-label={label}>
      {apps.map((a) => (
        <li key={a.app} className="rounded-sm bg-surface-2 px-1.5 text-xs text-text" title={a.app}>
          {appName(a)} <span className="text-subtle">{hoursText(a.seconds)}</span>
        </li>
      ))}
    </ul>
  )
}

function UserRow({ u, max }: { u: ActivityUser; max: number }) {
  const hasHours = u.active_seconds !== null
  const share = hasHours ? activeShare(u.active_seconds ?? 0, u.idle_seconds ?? 0) : null
  return (
    <li className="flex flex-col gap-1.5 py-2 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 text-sm">
        <span className="min-w-0 break-words font-medium text-text">{u.username}</span>
        {hasHours ? (
          <span className="tabular-nums text-muted">
            {istClock(u.first_active_at)} – {istClock(u.last_active_at)} · active{' '}
            <span className="font-medium text-text">{hoursText(u.active_seconds)}</span>, idle {hoursText(u.idle_seconds)}
            {share !== null ? <span className="text-subtle"> ({share}% active)</span> : null}
          </span>
        ) : null}
      </div>
      {hasHours ? <ActiveIdleBar active={u.active_seconds ?? 0} idle={u.idle_seconds ?? 0} max={max} /> : null}
      <AppChips apps={u.apps} label={`Top apps of ${u.username}`} />
    </li>
  )
}

function DayRow({ day, today, max, perUser }: { day: ActivityDay; today: string; max: number; perUser: boolean }) {
  const t = day.totals
  const label = activityDayLabel(day.day, today)
  const empty = t.users === 0
  // One user with work hours: the day's line is that person's line (the name moves up, the apps follow).
  const single = perUser && day.users.length === 1 ? day.users[0] : null
  const folded = single !== null && single.active_seconds !== null
  const share = activeShare(t.active_seconds, t.idle_seconds)
  return (
    <li className="flex flex-col gap-2 px-4 py-3" aria-label={label}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h3 className="text-sm font-medium text-text">
          {label}
          {folded ? <span className="font-normal text-muted"> · {single.username}</span> : null}
        </h3>
        {empty ? (
          <span className="text-sm text-subtle">No activity</span>
        ) : (
          <span className="text-sm tabular-nums text-muted">
            {istClock(t.first_active_at)} – {istClock(t.last_active_at)} · active{' '}
            <span className="font-medium text-text">{hoursText(t.active_seconds)}</span>, idle {hoursText(t.idle_seconds)}
            {t.users > 1 ? ` · ${t.users} users` : share !== null ? <span className="text-subtle"> ({share}% active)</span> : null}
          </span>
        )}
      </div>
      {empty ? null : <ActiveIdleBar active={t.active_seconds} idle={t.idle_seconds} max={max} />}
      {folded ? (
        <AppChips apps={single.apps} label={`Top apps of ${single.username}`} />
      ) : perUser && day.users.length > 0 ? (
        <ul className="ml-0 flex flex-col divide-y divide-border border-l-2 border-border pl-3 sm:ml-2">
          {day.users.map((u) => (
            <UserRow key={u.username} u={u} max={max} />
          ))}
        </ul>
      ) : null}
    </li>
  )
}

export function ActivityTab({ d }: { d: DeviceDetail }) {
  const [days, setDays] = useState<ActivityDays>(7)
  // The device page's Export starts on this period.
  useExportFilters('device', { activity_days: days })
  const q = useDeviceActivity(d.id, days)
  const data = q.data
  const today = istToday()

  if (q.isError && !data)
    return (
      <Card>
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      </Card>
    )

  const perUser = !!data && (data.work_hours || data.app_usage)
  const sum = data ? activitySummary(data.days) : null
  // One scale for every bar: the longest day of the range (a user's day is never longer than the device's total).
  const scale = data ? Math.max(0, ...data.days.map((x) => x.totals.active_seconds + x.totals.idle_seconds)) : 0
  const top = data?.app_usage ? topApps(data.days, 5) : []

  return (
    <div className="flex flex-col gap-4">
      {data && !perUser ? (
        <Banner kind="info" icon={<Lock />} title="Daily totals only">
          Work hours and app usage per person are personal data. Seeing names needs the right “See work hours per user” or
          “See app usage per user” (Staff page).
        </Banner>
      ) : null}
      <Card>
        <CardHeader
          title="Work hours"
          description="India time. Active = keyboard or mouse used within the last 5 minutes; idle = the breaks in between."
          actions={<DaysPicker value={days} onChange={setDays} />}
        />
        {q.isLoading && !data ? (
          <div className="flex flex-col gap-3 p-4">
            {Array.from({ length: 4 }).map((_, i) => (
              <Skeleton key={i} className="h-10 w-full" />
            ))}
          </div>
        ) : !data || (sum && sum.daysActive === 0) ? (
          <EmptyState icon={<Clock />} title={data?.needs_agent ? 'Needs agent 0.2.4' : 'No activity recorded yet'}>
            {data?.needs_agent
              ? 'Work hours and app usage come from the Orbit agent 0.2.4 or later. They start with the next agent update.'
              : `Nobody used this ${d.type === 'rdp_server' ? 'server' : 'PC'} in these ${days} days, or the agent has not sent its first numbers yet (every 5 minutes).`}
          </EmptyState>
        ) : (
          <>
            <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-border px-4 py-2 text-sm">
              <span className="text-muted">
                <span className="font-medium text-text">{sum?.daysActive}</span> of {days} days with activity · active{' '}
                <span className="font-medium text-text">{hoursText(sum?.active)}</span>, idle {hoursText(sum?.idle)}
                {perUser ? '' : ' (all users)'}
              </span>
              <Legend />
            </div>
            {top.length > 0 ? (
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-border px-4 py-2 text-sm">
                <span className="text-muted">Most used apps:</span>
                <AppChips apps={top} label={`Most used apps in ${days} days`} />
              </div>
            ) : null}
            <ul className="divide-y divide-border">
              {data.days.map((day) => (
                <DayRow key={day.day} day={day} today={today} max={scale} perUser={perUser} />
              ))}
            </ul>
            {data.last_update ? (
              <p className="border-t border-border px-4 py-2 text-xs text-subtle">
                Last numbers from the PC: {absoluteTime(data.last_update)}. Updated every 5 minutes.
              </p>
            ) : null}
          </>
        )}
      </Card>
    </div>
  )
}
