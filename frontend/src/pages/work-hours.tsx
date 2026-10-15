// Reports → Work hours (Phase 2b step I): first and last activity, active and idle time per user and day, from the
// Orbit session helper on each PC (agent 0.2.4). A summary per user for the period and the daily rows; the same as an
// Excel file (sheets Daily and Summary). Personal data: right reports.work_hours, audited downloads.
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { Clock, Download, Info } from 'lucide-react'
import {
  ACTIVE_NOTE,
  activeShare,
  dayLabel,
  getWorkHours,
  hoursText,
  istClock,
  periodLabel,
  useReportFilters,
  workHoursExcelUrl,
  type WorkRow,
  type WorkUser,
} from '@/lib/reports'
import { PcUserLine } from '@/components/pc-name'
import { Card, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Banner, EmptyState, ErrorState, Freshness, PageHeader } from '@/components/ui/feedback'
import { DownloadLink, ReportFilterBar } from '@/components/report-filters'
import { ExportButton } from '@/components/export/export-button'

function place(r: { branch_name: string | null; room_name: string | null }) {
  if (!r.branch_name) return <span className="text-subtle">No room yet</span>
  return (
    <span className="text-muted">
      {r.branch_name}
      {r.room_name ? <span className="text-subtle"> → </span> : null}
      {r.room_name}
    </span>
  )
}

export function WorkHoursPage() {
  const navigate = useNavigate()
  const { filters, period, error, update } = useReportFilters()
  const q = useQuery({
    queryKey: ['report-work-hours', filters],
    queryFn: () => getWorkHours(filters),
    enabled: !error,
    staleTime: 60_000,
  })
  const data = q.data
  const range = periodLabel(filters.from, filters.to)

  const userCols: Column<WorkUser>[] = [
    { key: 'user', header: 'User', sticky: true, sort: (u) => u.username.toLowerCase(), cell: (u) => <span className="font-medium text-text">{u.username}</span> },
    { key: 'days', header: 'Days present', align: 'right', sortDescFirst: true, sort: (u) => u.days_present, cell: (u) => u.days_present },
    { key: 'start', header: 'Average start', align: 'right', sort: (u) => u.avg_start, cell: (u) => u.avg_start ?? '—' },
    { key: 'end', header: 'Average end', align: 'right', sort: (u) => u.avg_end, cell: (u) => u.avg_end ?? '—' },
    {
      key: 'active',
      header: 'Active',
      align: 'right',
      sortDescFirst: true,
      sort: (u) => u.active_seconds,
      cell: (u) => <span className="font-medium text-text">{hoursText(u.active_seconds)}</span>,
    },
    { key: 'idle', header: 'Idle', align: 'right', hideBelow: 'md', sortDescFirst: true, sort: (u) => u.idle_seconds, cell: (u) => hoursText(u.idle_seconds) },
    {
      key: 'avg',
      header: 'Active a day',
      align: 'right',
      hideBelow: 'md',
      sortDescFirst: true,
      sort: (u) => u.avg_active_seconds,
      cell: (u) => hoursText(u.avg_active_seconds),
    },
    {
      key: 'pcs',
      header: 'PCs',
      hideBelow: 'lg',
      className: 'whitespace-normal',
      cell: (u) => <span className="font-mono text-[12.5px] text-muted">{u.pcs.join(', ')}</span>,
    },
  ]

  const dayCols: Column<WorkRow>[] = [
    { key: 'day', header: 'Day', sticky: true, sort: (r) => r.day, cell: (r) => dayLabel(r.day) },
    { key: 'user', header: 'User', sort: (r) => r.username.toLowerCase(), cell: (r) => <span className="font-medium text-text">{r.username}</span> },
    {
      key: 'pc',
      header: 'PC',
      sort: (r) => r.hostname,
      cell: (r) => (
        <span className="flex flex-col">
          <span className="font-mono text-[12.5px] text-text">{r.hostname}</span>
          <PcUserLine user={r.user_name} />
          {r.alias ? <span className="text-xs text-subtle">{r.alias}</span> : null}
        </span>
      ),
    },
    { key: 'where', header: 'Branch → Room', hideBelow: 'lg', sort: (r) => `${r.branch_name ?? ''} ${r.room_name ?? ''}`, cell: place },
    { key: 'first', header: 'First activity', align: 'right', sort: (r) => r.first_active_at, cell: (r) => istClock(r.first_active_at) },
    { key: 'last', header: 'Last activity', align: 'right', sort: (r) => r.last_active_at, cell: (r) => istClock(r.last_active_at) },
    {
      key: 'active',
      header: 'Active',
      align: 'right',
      sortDescFirst: true,
      sort: (r) => r.active_seconds,
      cell: (r) => <span className="font-medium text-text">{hoursText(r.active_seconds)}</span>,
    },
    {
      key: 'idle',
      header: 'Idle',
      align: 'right',
      hideBelow: 'md',
      sortDescFirst: true,
      sort: (r) => r.idle_seconds,
      cell: (r) => {
        const share = activeShare(r.active_seconds, r.idle_seconds)
        return (
          <span>
            {hoursText(r.idle_seconds)}
            {share !== null ? <span className="ml-1 text-xs text-subtle">({share}% active)</span> : null}
          </span>
        )
      },
    },
  ]

  const empty = (
    <EmptyState icon={<Clock />} title="No activity in this period">
      Work hours come from the Orbit session helper on each PC (agent 0.2.4). PCs with an older agent send nothing yet.
    </EmptyState>
  )

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Work hours"
        description="When each user started and stopped working, and how much of the time they were active, per day."
        actions={
          <>
            <Freshness asOf={data?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            <ExportButton
              page="work-hours"
              params={{ from: filters.from, to: filters.to, branch: filters.branchId, room: filters.roomId, user: filters.username }}
            />
            <DownloadLink href={workHoursExcelUrl(filters)} disabled={!!error}>
              <Download aria-hidden />
              Download Excel
            </DownloadLink>
          </>
        }
      />
      <Card className="mb-4 p-4">
        <ReportFilterBar filters={filters} period={period} error={error} update={update} />
      </Card>
      <Banner kind="info" icon={<Info />} title="How it is counted" className="mb-4">
        {ACTIVE_NOTE} Idle = signed in without using the keyboard or mouse. Times are India time.
      </Banner>

      {q.isError && !data ? (
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      ) : (
        <div className="flex flex-col gap-4">
          <Card>
            <CardHeader
              title="Summary per user"
              description={data ? `${range} · ${data.users.length} ${data.users.length === 1 ? 'user' : 'users'}` : range}
            />
            <DataTable
              caption="Work hours per user"
              rows={data?.users}
              loading={q.isLoading}
              columns={userCols}
              rowKey={(u) => u.username.toLowerCase()}
              onRowClick={(u) => update({ user: u.username })}
              initialSort={{ key: 'active', dir: 'desc' }}
              empty={empty}
            />
          </Card>
          <Card>
            <CardHeader
              title="Each day"
              description={data ? `${data.total_rows} ${data.total_rows === 1 ? 'row' : 'rows'}: one per user, PC and day` : undefined}
            />
            <DataTable
              caption="Work hours per day"
              rows={data?.rows}
              loading={q.isLoading}
              columns={dayCols}
              rowKey={(r) => `${r.day}-${r.device_id}-${r.username}`}
              onRowClick={(r) => navigate(`/devices/${r.device_id}`)}
              initialSort={{ key: 'day', dir: 'desc' }}
              empty={empty}
            />
            {data?.truncated ? (
              <p className="border-t border-border px-4 py-2 text-xs text-subtle">
                The first {data.rows.length} of {data.total_rows} rows are shown. The Excel file has all of them.
              </p>
            ) : null}
          </Card>
        </div>
      )}
    </div>
  )
}
