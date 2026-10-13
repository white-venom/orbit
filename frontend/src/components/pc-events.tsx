// The device page's Events tab (Phase 2b, agent 0.2.4): USB drives plugged in, blue screens, app crashes and hangs
// (Windows event logs, orbit.events), and local admin accounts added or removed (found by the Orbit backend).
import { useState } from 'react'
import { ChevronLeft, ChevronRight, History } from 'lucide-react'
import type { DeviceDetail } from '@/lib/types'
import {
  EVENT_FILTERS,
  EVENT_KIND_LABEL,
  EVENT_KIND_STATUS,
  EVENTS_PAGE,
  eventDetailRows,
  filterCount,
  useDeviceEvents,
  type DeviceEventItem,
} from '@/lib/pc-data'
import { absoluteTime, relativeTime } from '@/lib/format'
import { Card, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { StatusBadge } from '@/components/ui/status'
import { EmptyState, ErrorState, Skeleton } from '@/components/ui/feedback'
import { useExportFilters } from '@/lib/export/page-filters'

function EventRow({ e }: { e: DeviceEventItem }) {
  const rows = eventDetailRows(e)
  return (
    <li className="flex flex-col gap-1 px-4 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <StatusBadge status={{ kind: EVENT_KIND_STATUS[e.kind], label: EVENT_KIND_LABEL[e.kind] }} />
          <span className="min-w-0 break-words text-sm font-medium text-text">{e.title}</span>
        </span>
        <span className="shrink-0 text-xs tabular-nums text-muted">
          {absoluteTime(e.at)} <span className="text-subtle">· {relativeTime(e.at)}</span>
        </span>
      </div>
      {rows.length > 0 ? (
        <dl className="flex flex-wrap gap-x-4 gap-y-0.5 text-xs">
          {rows.map(([k, v]) => (
            <div key={k} className="flex min-w-0 gap-1">
              <dt className="text-subtle">{k}</dt>
              <dd className="min-w-0 break-all text-muted">{v}</dd>
            </div>
          ))}
        </dl>
      ) : null}
    </li>
  )
}

export function EventsTab({ d }: { d: DeviceDetail }) {
  const [filter, setFilter] = useState(EVENT_FILTERS[0].key)
  const [page, setPage] = useState(0)
  // The device page's Export starts on this kind of event.
  useExportFilters('device', { event_kind: filter === 'all' ? '' : filter })
  const kinds = EVENT_FILTERS.find((f) => f.key === filter)?.kinds ?? []
  const q = useDeviceEvents(d.id, kinds, EVENTS_PAGE, page * EVENTS_PAGE)
  const data = q.data
  const counts = data?.counts ?? {}
  const total = data?.total ?? 0
  const from = total === 0 ? 0 : page * EVENTS_PAGE + 1
  const to = Math.min(total, (page + 1) * EVENTS_PAGE)

  if (q.isError && !data)
    return (
      <Card>
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      </Card>
    )

  return (
    <Card>
      <CardHeader
        title="Events"
        description="USB drives plugged in, blue screens, programs that crashed or stopped responding, and admin accounts added or removed. Newest first."
      />
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2" role="group" aria-label="Show events">
        {EVENT_FILTERS.map((f) => (
          <button
            key={f.key}
            type="button"
            aria-pressed={filter === f.key}
            onClick={() => {
              setFilter(f.key)
              setPage(0)
            }}
            className={
              filter === f.key
                ? 'h-7 rounded-md border border-border-strong bg-surface-3 px-2.5 text-xs font-medium text-text'
                : 'h-7 rounded-md border border-border px-2.5 text-xs text-muted hover:text-text'
            }
          >
            {f.label}{' '}
            {/* On the selected chip's darker background the subtle grey falls just under 4.5:1. */}
            <span className={filter === f.key ? 'tabular-nums text-muted' : 'tabular-nums text-subtle'}>
              {data ? filterCount(counts, f.kinds) : ''}
            </span>
          </button>
        ))}
      </div>
      {q.isLoading && !data ? (
        <div className="flex flex-col gap-3 p-4">
          {Array.from({ length: 5 }).map((_, i) => (
            <Skeleton key={i} className="h-9 w-full" />
          ))}
        </div>
      ) : !data || data.items.length === 0 ? (
        <EmptyState icon={<History />} title={data?.needs_agent ? 'Needs agent 0.2.4' : 'No events'}>
          {data?.needs_agent
            ? 'USB, crash and admin events come from the Orbit agent 0.2.4 or later. They start with the next agent update.'
            : filter === 'all'
              ? 'Nothing recorded yet. The agent looks at the Windows event logs every 5 minutes (the first time 30 days back).'
              : 'None of this kind recorded.'}
        </EmptyState>
      ) : (
        <>
          <ul className="divide-y divide-border" aria-label="Events">
            {data.items.map((e) => (
              <EventRow key={e.id} e={e} />
            ))}
          </ul>
          {total > EVENTS_PAGE ? (
            <div className="flex items-center justify-between gap-3 border-t border-border px-4 py-2 text-sm">
              <span className="tabular-nums text-muted">
                {from}–{to} of {total}
              </span>
              <span className="flex gap-2">
                <Button size="sm" icon={<ChevronLeft />} disabled={page === 0} onClick={() => setPage(page - 1)}>
                  Newer
                </Button>
                <Button size="sm" icon={<ChevronRight />} disabled={to >= total} onClick={() => setPage(page + 1)}>
                  Older
                </Button>
              </span>
            </div>
          ) : null}
        </>
      )}
    </Card>
  )
}
