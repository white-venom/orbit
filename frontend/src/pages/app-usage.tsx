// Reports → App usage (Phase 2b step E): which programs people use and for how long (foreground time while signed in,
// from the Orbit session helper, agent 0.2.4). Top apps as a bar list and the top apps of each user; the same as an
// Excel file. Personal data: right reports.app_usage, audited downloads.
import { useQuery } from '@tanstack/react-query'
import { AppWindow, Download, Info } from 'lucide-react'
import {
  appName,
  appUsageExcelUrl,
  barWidths,
  getAppUsage,
  hoursText,
  periodLabel,
  useReportFilters,
  type UserApps,
} from '@/lib/reports'
import { Card, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Banner, EmptyState, ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { DownloadLink, ReportFilterBar } from '@/components/report-filters'
import { ExportButton } from '@/components/export/export-button'

const LIST_LIMIT = 25 // bars drawn; the rest are in the Excel file

export function AppUsagePage() {
  const { filters, period, error, update } = useReportFilters()
  const q = useQuery({
    queryKey: ['report-app-usage', filters],
    queryFn: () => getAppUsage(filters),
    enabled: !error,
    staleTime: 60_000,
  })
  const data = q.data
  const apps = data?.apps.slice(0, LIST_LIMIT) ?? []
  const widths = barWidths(apps)
  const hidden = (data?.apps.length ?? 0) - apps.length + (data?.more_apps ?? 0)

  const userCols: Column<UserApps>[] = [
    { key: 'user', header: 'User', sticky: true, sort: (u) => u.username.toLowerCase(), cell: (u) => <span className="font-medium text-text">{u.username}</span> },
    {
      key: 'total',
      header: 'Time in apps',
      align: 'right',
      sortDescFirst: true,
      sort: (u) => u.seconds,
      cell: (u) => <span className="font-medium text-text">{hoursText(u.seconds)}</span>,
    },
    {
      key: 'apps',
      header: 'Top apps',
      className: 'min-w-[240px] whitespace-normal',
      cell: (u) => (
        <ul className="flex flex-wrap gap-1.5 py-0.5" aria-label={`Top apps of ${u.username}`}>
          {u.apps.map((a) => (
            <li key={a.app} className="rounded-sm bg-surface-2 px-1.5 text-xs text-text">
              {appName(a)} <span className="text-subtle">{hoursText(a.seconds)}</span>
            </li>
          ))}
        </ul>
      ),
    },
    { key: 'count', header: 'Apps', align: 'right', hideBelow: 'md', sortDescFirst: true, sort: (u) => u.app_count, cell: (u) => u.app_count },
  ]

  const empty = (
    <EmptyState icon={<AppWindow />} title="No app usage in this period">
      App usage comes from the Orbit session helper on each PC (agent 0.2.4). PCs with an older agent send nothing yet.
    </EmptyState>
  )

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="App usage"
        description="Which programs people use, and for how long they had them in front."
        actions={
          <>
            <Freshness asOf={data?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            <ExportButton
              page="app-usage"
              params={{ from: filters.from, to: filters.to, branch: filters.branchId, room: filters.roomId, user: filters.username }}
            />
            <DownloadLink href={appUsageExcelUrl(filters)} disabled={!!error}>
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
        The time a program was the window in front while the user was active (keyboard or mouse within 5 minutes). Needs
        agent 0.2.4.
      </Banner>

      {q.isError && !data ? (
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      ) : (
        <div className="grid grid-cols-1 gap-4 2xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
          <Card className="self-start">
            <CardHeader
              title="Top apps"
              description={
                data
                  ? `${periodLabel(filters.from, filters.to)} · ${hoursText(data.total_seconds)} in total`
                  : periodLabel(filters.from, filters.to)
              }
            />
            {q.isLoading ? (
              <div className="flex flex-col gap-3 p-4">
                {Array.from({ length: 6 }).map((_, i) => (
                  <Skeleton key={i} className="h-8 w-full" />
                ))}
              </div>
            ) : apps.length === 0 ? (
              empty
            ) : (
              <ol className="flex flex-col gap-3 p-4" aria-label="Top apps">
                {apps.map((a, i) => (
                  <li key={a.app} className="flex flex-col gap-1">
                    <div className="flex items-baseline justify-between gap-3 text-sm">
                      <span className="min-w-0 truncate">
                        <span className="font-medium text-text">{appName(a)}</span>
                        {a.title ? <span className="ml-1.5 font-mono text-xs text-subtle">{a.app}</span> : null}
                      </span>
                      <span className="shrink-0 tabular-nums text-muted">
                        <span className="font-medium text-text">{hoursText(a.seconds)}</span> · {a.users}{' '}
                        {a.users === 1 ? 'user' : 'users'} · {a.pcs} {a.pcs === 1 ? 'PC' : 'PCs'}
                      </span>
                    </div>
                    <div className="h-2 rounded-sm bg-surface-2" aria-hidden>
                      <div className="h-2 rounded-sm" style={{ width: `${widths[i]}%`, background: 'var(--chart-1)' }} />
                    </div>
                  </li>
                ))}
              </ol>
            )}
            {hidden > 0 ? (
              <p className="border-t border-border px-4 py-2 text-xs text-subtle">
                {hidden} smaller {hidden === 1 ? 'app is' : 'apps are'} not listed here; the Excel file has all of them.
              </p>
            ) : null}
          </Card>
          <Card>
            <CardHeader title="Per user" description={data ? `${data.users.length} ${data.users.length === 1 ? 'user' : 'users'}` : undefined} />
            <DataTable
              caption="App usage per user"
              rows={data?.users}
              loading={q.isLoading}
              columns={userCols}
              rowKey={(u) => u.username.toLowerCase()}
              onRowClick={(u) => update({ user: u.username })}
              initialSort={{ key: 'total', dir: 'desc' }}
              empty={empty}
            />
          </Card>
        </div>
      )}
    </div>
  )
}
