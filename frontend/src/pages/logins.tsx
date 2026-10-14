import { useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ChevronLeft, ChevronRight, LogIn, Search } from 'lucide-react'
import { useLogons } from '@/lib/queries'
import { absoluteTime, DASH, formatNumber, relativeTime } from '@/lib/format'
import {
  LOGON_EVENT_KINDS,
  LOGON_RANGES,
  logonBadge,
  logonDomain,
  logonEventHint,
  logonEventStatus,
  logonRangeStart,
  logonSource,
  logonTypeHint,
  logonTypeLabel,
  type LogonRange,
} from '@/lib/logons'
import type { LogonEvent, LogonEventKind } from '@/lib/types'
import { PcName } from '@/components/pc-name'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, ErrorState, PageHeader } from '@/components/ui/feedback'
import { Input, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { ExportButton } from '@/components/export/export-button'
import { istDayOf, useExportFilters } from '@/lib/export/page-filters'

const PAGE_SIZE = 100

function RangePicks({ value, onChange }: { value: LogonRange; onChange: (v: LogonRange) => void }) {
  return (
    <div role="radiogroup" aria-label="Date range" className="inline-flex h-8 items-center rounded-md border border-border-strong p-0.5">
      {LOGON_RANGES.map((r) => (
        <button
          key={r.value}
          type="button"
          role="radio"
          aria-checked={value === r.value}
          onClick={() => onChange(r.value)}
          className={
            value === r.value
              ? 'h-6 rounded-sm bg-surface-3 px-2.5 text-xs font-medium text-text'
              : 'h-6 rounded-sm px-2.5 text-xs text-muted hover:text-text'
          }
        >
          {r.label}
        </button>
      ))}
    </div>
  )
}

function SourceName({ name, deviceId }: { name: string | null; deviceId: number | null }) {
  return deviceId ? (
    <Link to={`/devices/${deviceId}`} onClick={(ev) => ev.stopPropagation()} className="text-link hover:underline">
      {name}
    </Link>
  ) : (
    <span>{name}</span>
  )
}

function SourceCell({ e }: { e: LogonEvent }) {
  const src = logonSource(e)
  // Console logons and unlocks have no network source: the person was at the machine.
  if (src.kind === 'local') return <span className="text-subtle">{src.text}</span>
  const name = src.host ?? src.ip
  if (src.kind === 'session')
    // A failed unlock inside a Remote Desktop session: the person was at that session's PC, not at this machine.
    return name ? (
      <span className="flex flex-col leading-tight">
        <span className="text-xs text-subtle">In RDP session from</span>
        <span className="font-mono text-[12.5px]">
          <SourceName name={name} deviceId={src.deviceId} />
        </span>
        {src.host && src.ip ? <span className="font-mono text-xs text-subtle">{src.ip}</span> : null}
      </span>
    ) : (
      <span className="text-subtle">In an RDP session</span>
    )
  // Name and IP on two lines, so a long name never pushes the IP out of the table.
  return (
    <span className="flex flex-col font-mono text-[12.5px] leading-tight">
      <SourceName name={name} deviceId={src.deviceId} />
      {src.host && src.ip ? <span className="text-xs text-subtle">{src.ip}</span> : null}
    </span>
  )
}

function EventCell({ e }: { e: LogonEvent }) {
  const hint = logonEventHint(e)
  if (!hint) return <StatusBadge status={logonBadge(e)} />
  return (
    <Tooltip content={hint}>
      <span className="inline-flex">
        <StatusBadge status={logonBadge(e)} />
      </span>
    </Tooltip>
  )
}

export function LogonsTable({
  rows,
  loading,
  showDevice = true,
}: {
  rows: LogonEvent[] | undefined
  loading?: boolean
  showDevice?: boolean
}) {
  const navigate = useNavigate()
  const cols: Column<LogonEvent>[] = [
    {
      key: 'at',
      header: 'Time',
      cell: (e) => (
        <span className="tabular-nums text-muted">
          {absoluteTime(e.at)} <span className="text-subtle max-md:hidden">· {relativeTime(e.at)}</span>
        </span>
      ),
    },
    {
      key: 'user',
      header: 'User',
      cell: (e) => {
        const domain = logonDomain(e)
        return (
          <span>
            <span className="font-medium">{e.username}</span>
            {domain ? <span className="text-subtle max-lg:hidden"> · {domain}</span> : null}
          </span>
        )
      },
    },
    { key: 'event', header: 'Event', cell: (e) => <EventCell e={e} /> },
    ...(showDevice
      ? [
          {
            key: 'pc',
            header: 'PC',
            mono: true,
            cell: (e: LogonEvent) => (
              <PcName name={e.hostname} user={e.user_name}>
                <Link to={`/devices/${e.device_id}`} onClick={(ev) => ev.stopPropagation()} className="text-link hover:underline">
                  {e.hostname}
                </Link>
              </PcName>
            ),
          },
          {
            key: 'where',
            header: 'Branch → Room',
            hideBelow: 'md' as const,
            cell: (e: LogonEvent) =>
              e.branch_name ? (
                <span className="text-muted">
                  {e.branch_name}
                  {e.room_name ? <span className="text-subtle"> → </span> : null}
                  {e.room_name}
                </span>
              ) : (
                <span className="text-subtle">No room yet</span>
              ),
          },
        ]
      : []),
    {
      key: 'type',
      header: 'Logon type',
      hideBelow: 'lg',
      cell: (e) =>
        e.logon_type !== null ? (
          <Tooltip content={logonTypeHint(e.logon_type)}>
            <span>{logonTypeLabel(e)}</span>
          </Tooltip>
        ) : (
          <span className="text-subtle">{DASH}</span>
        ),
    },
    { key: 'source', header: 'Source', hideBelow: 'lg', cell: (e) => <SourceCell e={e} /> },
  ]
  return (
    <DataTable
      caption="Login history"
      rows={rows}
      loading={loading}
      columns={cols}
      rowKey={(e) => e.id}
      pageSize={PAGE_SIZE}
      onRowClick={showDevice ? (e) => navigate(`/devices/${e.device_id}`) : undefined}
      empty={
        <EmptyState icon={<LogIn />} title="No logins found">
          Try a longer date range or clear the filters.
        </EmptyState>
      }
    />
  )
}

/** Filters + server-paged table. Used by the Login history page and the device "Logins" tab. */
export function LogonHistory({ deviceId }: { deviceId?: number }) {
  const [user, setUser] = useState('')
  const [event, setEvent] = useState<LogonEventKind | ''>('')
  const [range, setRange] = useState<LogonRange>('7d')
  const [page, setPage] = useState(0)
  const from = useMemo(() => logonRangeStart(range), [range])
  // The Export button starts on what this list shows (the Login history page; a device page's logins dates).
  useExportFilters(deviceId === undefined ? 'logins' : 'device', deviceId === undefined ? { username: user.trim(), event, range } : { from: istDayOf(from) })
  const q = useLogons({
    device_id: deviceId,
    username: user.trim(),
    event,
    from,
    limit: PAGE_SIZE,
    offset: page * PAGE_SIZE,
  })
  const total = q.data?.total ?? 0
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE))

  return (
    <>
      <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
        <div className="relative min-w-[200px] max-w-sm flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
          <Input
            aria-label="Search by user"
            placeholder="Username…"
            className="pl-8"
            value={user}
            onChange={(e) => {
              setUser(e.target.value)
              setPage(0)
            }}
          />
        </div>
        <NativeSelect
          aria-label="Event type"
          className="w-40"
          value={event}
          onChange={(e) => {
            setEvent(e.target.value as LogonEventKind | '')
            setPage(0)
          }}
        >
          <option value="">All events</option>
          {LOGON_EVENT_KINDS.map((k) => (
            <option key={k} value={k}>
              {logonEventStatus[k].label}
            </option>
          ))}
        </NativeSelect>
        <RangePicks
          value={range}
          onChange={(v) => {
            setRange(v)
            setPage(0)
          }}
        />
        <span className="ml-auto text-xs text-subtle">{q.data ? `${formatNumber(total)} events` : null}</span>
      </div>
      {q.isError && !q.data ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <LogonsTable rows={q.data?.items} loading={q.isLoading} showDevice={deviceId === undefined} />
      )}
      {total > PAGE_SIZE ? (
        <div className="flex items-center justify-between gap-2 border-t border-border px-3 py-2 text-xs text-muted">
          <span className="tabular-nums">
            {formatNumber(page * PAGE_SIZE + 1)}–{formatNumber(Math.min(total, (page + 1) * PAGE_SIZE))} of {formatNumber(total)}
          </span>
          <div className="flex gap-1">
            <Button size="icon-sm" variant="ghost" aria-label="Newer events" disabled={page === 0} onClick={() => setPage(page - 1)}>
              <ChevronLeft />
            </Button>
            <Button
              size="icon-sm"
              variant="ghost"
              aria-label="Older events"
              disabled={page >= pages - 1}
              onClick={() => setPage(page + 1)}
            >
              <ChevronRight />
            </Button>
          </div>
        </div>
      ) : null}
    </>
  )
}

export function LoginsPage() {
  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Login history"
        description="Who logged in on which PC or server, and when. Includes logoffs, failed logons and screen locks."
        actions={<ExportButton page="logins" />}
      />
      <Card>
        <LogonHistory />
      </Card>
    </div>
  )
}
