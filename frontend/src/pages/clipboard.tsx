// Reports → Copy-paste: what was copied on each PC (Orbit tray app) and which files went to USB drives.
// Copies only (Windows has no paste event). Personal data: right reports.clipboard, audited views and downloads.
import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ClipboardList, Download, Info } from 'lucide-react'
import {
  appHint,
  bytesText,
  CLIP_MAX_DAYS,
  clipboardExcelUrl,
  dayBars,
  getClipboardDetail,
  getClipboardReport,
  isClipKind,
  KIND_LABELS,
  KIND_ORDER,
  sizeText,
  type ClipDetail,
  type ClipFilters,
  type ClipRow,
} from '@/lib/clipboard'
import { dayLabel, istClock, periodLabel, rangeError, useReportFilters } from '@/lib/reports'
import { useDevices } from '@/lib/queries'
import { formatNumber } from '@/lib/format'
import { PcName } from '@/components/pc-name'
import { Card, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Dialog } from '@/components/ui/dialog'
import { Banner, EmptyState, ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Field, NativeSelect } from '@/components/ui/form'
import { StatTile } from '@/components/ui/stat-tile'
import { DownloadLink, ReportFilterBar } from '@/components/report-filters'
import { ExportButton } from '@/components/export/export-button'

const MAX_LIST = 10

function whenText(ts: string): string {
  const day = ts ? istDay(ts) : ''
  return `${day ? dayLabel(day) : ''} ${istClock(ts)}`.trim()
}

/** The IST day ("YYYY-MM-DD") of a UTC time. */
function istDay(ts: string): string {
  const t = Date.parse(ts)
  if (Number.isNaN(t)) return ''
  return new Date(t + 5.5 * 3600_000).toISOString().slice(0, 10)
}

const pcName = (r: Pick<ClipRow, 'hostname' | 'alias'>) => r.hostname

function KindBadge({ kind }: { kind: ClipRow['kind'] }) {
  const warn = kind === 'excluded' || kind === 'throttled'
  return (
    <span
      className={`inline-block whitespace-nowrap rounded-sm px-1.5 text-xs ${warn ? 'bg-surface-2 text-subtle' : 'bg-surface-2 text-text'}`}
    >
      {KIND_LABELS[kind]}
    </span>
  )
}

export function ClipboardPage() {
  const { filters: base, period, update } = useReportFilters()
  const error = rangeError(base.from, base.to, CLIP_MAX_DAYS) // this report keeps at most 92 days per request
  const [params] = useSearchParams()
  const deviceRaw = Number(params.get('device'))
  const deviceId = Number.isInteger(deviceRaw) && deviceRaw > 0 ? deviceRaw : null
  const kindRaw = params.get('kind')
  const kind = isClipKind(kindRaw) ? kindRaw : ''
  const filters: ClipFilters = { ...base, deviceId, kind }
  const [openId, setOpenId] = useState<number | null>(null)

  const q = useQuery({
    queryKey: ['report-clipboard', filters],
    queryFn: () => getClipboardReport(filters),
    enabled: !error,
    staleTime: 60_000,
  })
  const data = q.data
  const pcs = useDevices({ branch_id: filters.branchId, room_id: filters.roomId, limit: 500 })
  const pcOptions = useMemo(
    () => [...(pcs.data?.items ?? [])].sort((a, b) => a.hostname.localeCompare(b.hostname)),
    [pcs.data],
  )

  const label = periodLabel(filters.from, filters.to)
  const forPeriod = period === 'today' ? 'today' : period === 'week' ? 'this week' : period === 'month' ? 'this month' : label
  const bars = useMemo(() => dayBars(data?.per_day ?? []), [data])

  const cols: Column<ClipRow>[] = [
    { key: 'time', header: 'Time', sticky: true, sort: (r) => r.at, sortDescFirst: true, cell: (r) => <span className="whitespace-nowrap tabular-nums">{whenText(r.at)}</span> },
    { key: 'user', header: 'User', sort: (r) => r.username.toLowerCase(), cell: (r) => <span className="font-medium text-text">{r.username}</span> },
    {
      key: 'pc',
      header: 'PC',
      hideBelow: 'md',
      sort: (r) => r.hostname.toLowerCase(),
      cell: (r) => (
        <PcName name={r.hostname} user={r.user_name}>
          <span>
            {pcName(r)}
            {r.alias ? <span className="ml-1.5 text-subtle">{r.alias}</span> : null}
          </span>
        </PcName>
      ),
    },
    { key: 'app', header: 'App', hideBelow: 'md', sort: (r) => r.app ?? '', cell: (r) => r.app ?? '—' },
    { key: 'type', header: 'Type', sort: (r) => r.kind, cell: (r) => <KindBadge kind={r.kind} /> },
    { key: 'size', header: 'Size', className: 'min-w-[160px] whitespace-normal', cell: (r) => <span className="text-muted">{sizeText(r)}</span> },
  ]

  const empty = (
    <EmptyState icon={<ClipboardList />} title="No copies recorded in this period">
      PCs need the new Orbit tray app to report copies. A PC&apos;s Restrictions profile can also turn the copy report off.
    </EmptyState>
  )

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Copy-paste"
        description="What was copied, by whom and from which app, and files copied to USB drives."
        actions={
          <>
            <Freshness asOf={data?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            <ExportButton
              page="copy-paste"
              params={{
                from: filters.from,
                to: filters.to,
                branch: filters.branchId,
                room: filters.roomId,
                user: filters.username,
                device: filters.deviceId,
                kind: filters.kind,
              }}
            />
            <DownloadLink href={clipboardExcelUrl(filters)} disabled={!!error}>
              <Download aria-hidden />
              Download Excel
            </DownloadLink>
          </>
        }
      />
      <Card className="mb-4 p-4">
        <ReportFilterBar filters={base} period={period} error={error} update={update} />
        <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="PC">
            {(p) => (
              <NativeSelect {...p} value={deviceId ?? ''} onChange={(e) => update({ device: e.target.value || null })}>
                <option value="">All PCs</option>
                {deviceId !== null && !pcOptions.some((d) => d.id === deviceId) ? <option value={deviceId}>PC #{deviceId}</option> : null}
                {pcOptions.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.hostname}
                    {d.user_name ? ` (${d.user_name})` : ''}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
          <Field label="Type">
            {(p) => (
              <NativeSelect {...p} value={kind} onChange={(e) => update({ kind: e.target.value || null })}>
                <option value="">All types</option>
                {KIND_ORDER.map((k) => (
                  <option key={k} value={k}>
                    {KIND_LABELS[k]}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
        </div>
      </Card>
      <Banner kind="info" icon={<Info />} title="Copies only" className="mb-4">
        Windows has no paste event, so pastes can&apos;t be seen. The copied text itself is not kept unless IT turns on a
        short preview for those PCs (Restrictions → Copy-paste report). Needs the new Orbit tray app.
      </Banner>

      {q.isError && !data ? (
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      ) : (
        <div className="flex flex-col gap-4">
          {/* One quiet card for the four numbers (hairlines between them), as on the Overview. */}
          <Card className="overflow-hidden">
            <div className="-mb-px -mr-px grid grid-cols-2 lg:grid-cols-4">
              <StatTile flat label={`Copies ${forPeriod}`} value={data?.summary.copies} loading={q.isLoading} />
              <StatTile flat label={`Files to USB ${forPeriod}`} value={data?.summary.usb_files} loading={q.isLoading} />
              <StatTile flat label={`PCs ${forPeriod}`} value={data?.summary.pcs} loading={q.isLoading} />
              <StatTile flat label={`Users ${forPeriod}`} value={data?.summary.users} loading={q.isLoading} />
            </div>
          </Card>

          <Card>
            <CardHeader
              title="Per day"
              description={
                data
                  ? `${label} · ${formatNumber(data.summary.excluded)} hidden, ${formatNumber(data.summary.throttled)} over the limit`
                  : label
              }
            />
            {q.isLoading ? (
              <Skeleton className="m-4 h-32" />
            ) : !data || data.per_day.length === 0 ? (
              <p className="p-4 text-sm text-muted">No days in this period.</p>
            ) : (
              <div className="p-4">
                <div className="mb-2 flex gap-4 text-xs text-muted">
                  <span className="inline-flex items-center gap-1.5">
                    <span className="size-2.5 rounded-sm" style={{ background: 'var(--chart-1)' }} aria-hidden /> Copies
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="size-2.5 rounded-sm" style={{ background: 'var(--chart-2)' }} aria-hidden /> Files to USB
                  </span>
                </div>
                <div className="overflow-x-auto">
                  <ul className="flex h-32 items-end gap-1" style={{ minWidth: `${Math.min(data.per_day.length * 14, 5200)}px` }} aria-label="Copies per day">
                    {data.per_day.map((d, i) => (
                      <li
                        key={d.day}
                        className="flex h-full min-w-[10px] flex-1 items-end justify-center gap-px"
                        title={`${dayLabel(d.day)}: ${formatNumber(d.copies)} copies, ${formatNumber(d.usb_files)} files to USB`}
                      >
                        <span className="sr-only">
                          {dayLabel(d.day)}: {d.copies} copies, {d.usb_files} files to USB
                        </span>
                        <span className="w-full max-w-4 rounded-t-sm" style={{ height: `${bars[i].copies}%`, background: 'var(--chart-1)' }} aria-hidden />
                        <span className="w-full max-w-4 rounded-t-sm" style={{ height: `${bars[i].usb}%`, background: 'var(--chart-2)' }} aria-hidden />
                      </li>
                    ))}
                  </ul>
                </div>
                {data.per_day.length <= 31 ? (
                  <div className="mt-1 flex justify-between text-xs text-subtle">
                    <span>{dayLabel(data.per_day[0].day)}</span>
                    <span>{dayLabel(data.per_day[data.per_day.length - 1].day)}</span>
                  </div>
                ) : null}
              </div>
            )}
          </Card>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <Card className="self-start">
              <CardHeader title="Top users" description="Click a user to filter" />
              {q.isLoading ? (
                <Skeleton className="m-4 h-24" />
              ) : !data || data.top_users.length === 0 ? (
                <p className="p-4 text-sm text-muted">No users in this period.</p>
              ) : (
                <ul className="divide-y divide-border">
                  {data.top_users.slice(0, MAX_LIST).map((u) => (
                    <li key={u.username}>
                      <button
                        type="button"
                        onClick={() => update({ user: u.username })}
                        className="flex w-full items-baseline justify-between gap-3 px-4 py-2 text-left text-sm hover:bg-surface-2"
                      >
                        <span className="min-w-0 truncate font-medium text-text">{u.username}</span>
                        <span className="shrink-0 tabular-nums text-muted">
                          {formatNumber(u.copies)} copies{u.usb_files > 0 ? ` · ${formatNumber(u.usb_files)} to USB` : ''}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
            <Card className="self-start">
              <CardHeader title="Top apps" />
              {q.isLoading ? (
                <Skeleton className="m-4 h-24" />
              ) : !data || data.top_apps.length === 0 ? (
                <p className="p-4 text-sm text-muted">No apps in this period.</p>
              ) : (
                <ul className="divide-y divide-border">
                  {data.top_apps.slice(0, MAX_LIST).map((a) => (
                    <li key={a.app} className="flex items-baseline justify-between gap-3 px-4 py-2 text-sm">
                      <span className="min-w-0 truncate font-medium text-text">{a.app}</span>
                      <span className="shrink-0 tabular-nums text-muted">{formatNumber(a.copies)} copies</span>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>

          <Card>
            <CardHeader title="Copies" description={data ? `${formatNumber(data.total_rows)} in ${label}` : label} />
            <DataTable
              caption="Copies and files copied to USB"
              rows={data?.items}
              loading={q.isLoading}
              columns={cols}
              rowKey={(r) => r.id}
              onRowClick={(r) => setOpenId(r.id)}
              initialSort={{ key: 'time', dir: 'desc' }}
              empty={empty}
            />
            {data?.truncated ? (
              <p className="border-t border-border px-4 py-2 text-xs text-subtle">
                Showing the newest {formatNumber(data.items.length)} of {formatNumber(data.total_rows)}; the Excel file has all.
              </p>
            ) : null}
          </Card>
        </div>
      )}
      <ClipDialog id={openId} onClose={() => setOpenId(null)} />
    </div>
  )
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[96px_minmax(0,1fr)] gap-3 py-1.5 text-sm sm:grid-cols-[128px_minmax(0,1fr)]">
      <dt className="text-muted">{label}</dt>
      <dd className="min-w-0 break-words text-text">{children}</dd>
    </div>
  )
}

function ClipDialog({ id, onClose }: { id: number | null; onClose: () => void }) {
  const q = useQuery({
    queryKey: ['report-clipboard-detail', id],
    queryFn: () => getClipboardDetail(id as number),
    enabled: id !== null,
    staleTime: 60_000,
  })
  const d: ClipDetail | undefined = q.data
  const hint = appHint(d?.app)
  return (
    <Dialog
      open={id !== null}
      onOpenChange={(v) => {
        if (!v) onClose()
      }}
      title="Copy details"
      description={d ? KIND_LABELS[d.kind] : undefined}
      size="detail"
    >
      {q.isLoading ? (
        <div className="flex flex-col gap-2">
          {Array.from({ length: 5 }).map((_, i) => (
            <Skeleton key={i} className="h-6 w-full" />
          ))}
        </div>
      ) : q.isError || !d ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <>
          <dl className="divide-y divide-border">
            <Row label="Time">{whenText(d.at)} (India time)</Row>
            <Row label="User">{d.username}</Row>
            <Row label="PC">
              {d.hostname}
              {d.alias ? <span className="ml-1.5 text-subtle">{d.alias}</span> : null}
              {d.user_name ? <div className="text-muted">User: {d.user_name}</div> : null}
              <div className="text-muted">{d.branch_name ? (d.room_name ? `${d.branch_name} → ${d.room_name}` : d.branch_name) : 'No room yet'}</div>
            </Row>
            <Row label="Session">{d.session_id ?? '—'}</Row>
            <Row label="App">
              {d.app ?? '—'}
              {hint ? <div className="text-muted">{hint}</div> : null}
            </Row>
            <Row label="Window">{d.window_title || '—'}</Row>
            <Row label="Type">{KIND_LABELS[d.kind]}</Row>
            <Row label="Size">{sizeText(d)}</Row>
            {d.format ? <Row label="Format">{d.format}</Row> : null}
            {d.sha256 ? (
              <Row label="SHA-256">
                <span className="break-all font-mono text-xs">{d.sha256}</span>
              </Row>
            ) : null}
          </dl>
          {d.files.length > 0 ? (
            <div className="mt-3">
              <h3 className="mb-1 text-sm font-medium text-text">Files</h3>
              <ul className="max-h-48 divide-y divide-border overflow-y-auto rounded-md border border-border text-sm">
                {d.files.map((f, i) => (
                  <li key={`${f.name}-${i}`} className="flex items-baseline justify-between gap-3 px-3 py-1.5">
                    <span className="min-w-0 break-all">{f.name}</span>
                    <span className="shrink-0 tabular-nums text-muted">{f.size === null ? '—' : bytesText(f.size)}</span>
                  </li>
                ))}
              </ul>
              {d.files_count !== null && d.files_count > d.files.length ? (
                <p className="mt-1 text-xs text-subtle">Only the first {d.files.length} names are kept.</p>
              ) : null}
            </div>
          ) : null}
          {d.preview !== null ? (
            <div className="mt-3">
              <h3 className="mb-1 text-sm font-medium text-text">Preview</h3>
              <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words rounded-md bg-surface-2 p-3 font-mono text-xs text-text">
                {d.preview}
              </pre>
              <p className="mt-1 text-xs text-subtle">
                Shown because this PC&apos;s policy keeps a short preview; this view is recorded in the audit log.
              </p>
            </div>
          ) : null}
        </>
      )}
    </Dialog>
  )
}
