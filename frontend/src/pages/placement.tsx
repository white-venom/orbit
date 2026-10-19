// PC placement: which PCs are not in their room, or are used in the wrong role. Chips first, a short list, details on
// click (components/placement-dialog.tsx).
import { useMemo, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { MapPinCheck, Search } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { Button } from '@/components/ui/button'
import { PcUserLine } from '@/components/pc-name'
import { absoluteTime, relativeTime, DASH } from '@/lib/format'
import {
  PLACEMENT_CHIPS,
  placementApi,
  placementView,
  setupHints,
  usePlacementList,
  usePlacementSettings,
  usePlacementSummary,
  type PlacementFilter,
  type PlacementRow,
} from '@/lib/placement'
import { Card, CardHeader } from '@/components/ui/card'
import { Banner, EmptyState, ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Checkbox, Input } from '@/components/ui/form'
import { StatusText } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { Mono } from '@/components/domain'
import { PlacementDialog, PLACED_BY_HAND } from '@/components/placement-dialog'
import { ExportButton } from '@/components/export/export-button'
import { cn } from '@/lib/utils'
import type { StatusKind } from '@/lib/status'

const chipTone: Record<StatusKind, string> = {
  ok: 'text-ok',
  warn: 'text-warn',
  crit: 'text-crit',
  info: 'text-info',
  unknown: 'text-muted',
}

const FILTER_TITLE: Record<PlacementFilter, string> = {
  attention: 'Needs a look',
  ok: 'In place',
  possible_move: 'Possibly moved',
  moved: 'In the wrong room',
  role_misuse: 'Used in the wrong role',
  unknown: 'Not checked yet',
  snoozed: 'Allowed for a while',
  all: 'All checked PCs',
}

export function PlacementPage() {
  const [filter, setFilter] = useState<PlacementFilter>('attention')
  const [q, setQ] = useState('')
  const [open, setOpen] = useState<PlacementRow | null>(null)
  const { can, isSuperAdmin } = useAuth()
  const qc = useQueryClient()
  const checkAll = useMutation({
    mutationFn: placementApi.evaluateAll,
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['placement'] }),
  })
  const keep = useMutation({
    mutationFn: (r: PlacementRow) => placementApi.keepInRoom(r.device_id, !r.keep_in_room),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['placement'] }),
  })
  const summary = usePlacementSummary()
  const list = usePlacementList(filter)
  const s = summary.data
  const attention = s ? s.counts.possible_move + s.counts.moved + s.counts.role_misuse : 0
  const hints = s ? setupHints(s) : []

  const rows = useMemo(() => {
    const items = list.data?.items
    if (!items) return undefined
    const needle = q.trim().toLowerCase()
    if (!needle) return items
    return items.filter((r) =>
      [r.hostname, r.alias ?? '', r.user_name ?? '', r.assigned_room ?? '', r.seen_room ?? ''].some((v) => v.toLowerCase().includes(needle)),
    )
  }, [list.data, q])

  const cols: Column<PlacementRow>[] = [
    {
      key: 'device',
      header: 'Device',
      sort: (r) => (r.alias || r.hostname).toLowerCase(),
      cell: (r) => (
        <span className="flex min-w-0 flex-col leading-tight">
          <span className="block max-w-36 truncate font-medium sm:max-w-48" title={r.alias || r.hostname}>
            {r.alias || <Mono>{r.hostname}</Mono>}
          </span>
          <PcUserLine user={r.user_name} />
          <StatusText status={placementView(r.status, r.snoozed)} className="text-xs" />
          {r.keep_in_room ? <span className="text-xs text-info">{PLACED_BY_HAND}</span> : null}
        </span>
      ),
    },
    {
      key: 'belongs',
      header: 'Belongs to',
      sort: (r) => r.assigned_room ?? '',
      cell: (r) => (
        <span className="block max-w-32 truncate text-muted sm:max-w-44" title={r.assigned_room ?? ''}>
          {r.assigned_room ?? DASH}
        </span>
      ),
    },
    {
      key: 'seen',
      header: 'Seen in',
      sort: (r) => r.seen_room ?? '',
      cell: (r) =>
        r.status === 'ok' ? (
          <span className="text-subtle">Same room</span>
        ) : (
          <span className="block max-w-44 truncate" title={r.headline}>
            {r.status === 'role_misuse' && r.seen_room_id === r.assigned_room_id ? 'Wrong role' : (r.seen_room ?? 'Unknown room')}
          </span>
        ),
      hideBelow: 'sm',
    },
    {
      key: 'since',
      header: 'Since',
      align: 'right',
      sort: (r) => (r.since ? Date.parse(r.since) : null),
      cell: (r) =>
        r.since ? (
          <Tooltip content={absoluteTime(r.since)}>
            <span className="text-muted">{relativeTime(r.since)}</span>
          </Tooltip>
        ) : (
          DASH
        ),
      hideBelow: 'md',
    },
    ...(can('placement.manage')
      ? [
          {
            key: 'keep',
            header: '',
            align: 'right' as const,
            cell: (r: PlacementRow) => (
              <Button
                size="sm"
                variant="ghost"
                loading={keep.isPending && keep.variables?.device_id === r.device_id}
                onClick={(e) => {
                  e.stopPropagation()
                  keep.mutate(r)
                }}
              >
                {r.keep_in_room ? 'Stop keeping here' : 'Keep in this room'}
              </Button>
            ),
            hideBelow: 'sm' as const,
          },
        ]
      : []),
  ]

  return (
    <div className="mx-auto max-w-[1200px]">
      <PageHeader
        title="Placement"
        description="Every PC in its own room, used only for its job. Orbit checks every 5 minutes."
        actions={
          <span className="flex items-center gap-2">
            <ExportButton page="placement" params={{ filter, q }} />
            {can('placement.manage') ? (
              <Button size="sm" loading={checkAll.isPending} onClick={() => checkAll.mutate()}>
                Check all now
              </Button>
            ) : null}
            <Freshness asOf={s?.last_checked_at} onRefresh={() => void summary.refetch()} refreshing={summary.isFetching} />
          </span>
        }
      />

      {hints.length > 0 ? (
        <Banner kind="info" icon={<MapPinCheck />} title="Set up the rooms" className="mb-4">
          {hints.join(' ')}
        </Banner>
      ) : null}

      {/* Chips: counts first; a click filters the list. */}
      <div className="mb-4 flex flex-wrap gap-2" role="group" aria-label="Filter by placement">
        <ChipButton
          active={filter === 'attention'}
          label="Needs a look"
          count={s ? attention : null}
          tone={attention > 0 ? 'crit' : 'ok'}
          onClick={() => setFilter('attention')}
        />
        {PLACEMENT_CHIPS.map((c) => (
          <ChipButton
            key={c.filter}
            active={filter === c.filter}
            label={c.label}
            count={s ? c.count(s.counts) : null}
            tone={c.kind}
            onClick={() => setFilter(c.filter)}
          />
        ))}
        {s && s.counts.unknown > 0 ? (
          <ChipButton
            active={filter === 'unknown'}
            label="Not checked"
            count={s.counts.unknown}
            tone="unknown"
            onClick={() => setFilter('unknown')}
          />
        ) : null}
      </div>

      <Card className="min-w-0">
        <CardHeader
          title={FILTER_TITLE[filter]}
          description={list.data ? `${list.data.total} PCs` : undefined}
        />
        <div className="border-b border-border p-3">
          <div className="relative max-w-sm">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
            <Input aria-label="Filter PCs" placeholder="PC or room…" className="pl-8" value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
        </div>
        {list.isError && !list.data ? (
          <ErrorState error={list.error} onRetry={() => void list.refetch()} />
        ) : (
          <DataTable
            caption={FILTER_TITLE[filter]}
            rows={rows}
            loading={list.isLoading}
            columns={cols}
            rowKey={(r) => r.device_id}
            onRowClick={(r) => setOpen(r)}
            empty={
              <EmptyState icon={<MapPinCheck />} title={q ? 'No PC matches the filter' : filter === 'attention' ? 'Every PC is in place' : 'No PCs here'}>
                {filter === 'attention' && !q ? 'No PC is in the wrong room or used in the wrong role.' : undefined}
              </EmptyState>
            }
          />
        )}
      </Card>

      {/* The setting comes after the list: the page leads with what needs a look. */}
      {isSuperAdmin ? <IpRangeSwitch /> : null}

      {open ? <PlacementDialog deviceId={open.device_id} title={open.alias || open.hostname} onClose={() => setOpen(null)} /> : null}
    </div>
  )
}

function IpRangeSwitch() {
  const qc = useQueryClient()
  const settings = usePlacementSettings()
  const m = useMutation({
    mutationFn: (on: boolean) => placementApi.updateSettings({ use_ip_ranges: on }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['placement'] }),
  })
  if (!settings.data) return null
  return (
    <div className="mt-6 border-t border-border px-1 pt-4">
      <Checkbox
        checked={settings.data.use_ip_ranges}
        disabled={m.isPending}
        onCheckedChange={(v) => m.mutate(v)}
        label="Place PCs by room IP ranges"
        description="On: a PC whose IP is in another room's range is flagged as in the wrong room. Off: IP ranges raise no alerts and move nothing; the other checks (switch port, monitors, gateway, role) keep working."
      />
      {m.isError ? (
        <p role="alert" className="mt-2 text-sm text-crit">
          {m.error instanceof Error ? m.error.message : 'Could not save'}
        </p>
      ) : null}
    </div>
  )
}

function ChipButton({
  active,
  label,
  count,
  tone,
  onClick,
}: {
  active: boolean
  label: string
  count: number | null
  tone: StatusKind
  onClick: () => void
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={cn(
        'inline-flex h-8 items-center gap-2 rounded-md border px-3 text-sm transition-colors duration-[120ms]',
        active ? 'border-primary bg-surface-2 font-medium text-text' : 'border-border bg-surface text-muted hover:bg-surface-2',
      )}
    >
      {label}
      {count === null ? (
        <Skeleton className="h-3 w-4" />
      ) : (
        <span className={cn('font-semibold tabular-nums', count > 0 ? chipTone[tone] : 'text-subtle')}>{count}</span>
      )}
    </button>
  )
}
