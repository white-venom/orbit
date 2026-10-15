// "Data used" building blocks: device page section (network cards + daily chart), the per-site table from the
// firewall logs, and the Overview's "Top data users today". API: lib/data-usage.ts.
import { useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from 'recharts'
import { ArrowRight, Globe, Info } from 'lucide-react'
import { absoluteTime, relativeTime, DASH } from '@/lib/format'
import { SITE_RANGES, useDeviceDataUsage, useDeviceSites, useTopDataUsers } from '@/lib/data-usage-queries'
import { cn } from '@/lib/utils'
import {
  chartRows,
  dayLabel,
  DATA_USED_HINT,
  downUpLabel,
  formatAxisBytes,
  formatBytes,
  isSpecialSite,
  istDay,
  noCountersText,
  periodLabel,
  periodRanges,
  RANGE_LABEL,
  shortHistoryNote,
  siteDetail,
  siteLabel,
  SITES_HINT,
  SITES_SETUP,
  totalBytes,
  type DayUsage,
  type DeviceSites,
  type FleetSite,
  type SiteRange,
  type SiteUsage,
  type UsageRange,
} from '@/lib/data-usage'
import { purposeStatus } from '@/lib/networks'
import type { DataTotals, DeviceDetail } from '@/lib/types'
import { PurposeSplit } from '@/components/purpose-split'
import { PcUserLine } from '@/components/pc-name'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, ErrorState, Skeleton } from '@/components/ui/feedback'
import { Popover } from '@/components/ui/popover'
import { StatusBadge } from '@/components/ui/status'
import { Mono } from '@/components/domain'

// ---- Small pieces ------------------------------------------------------------------------------------------------

/** "↓ 1.2 GB ↑ 80 MB" with words for screen readers. */
export function DownUp({ t, className }: { t: DataTotals | null | undefined; className?: string }) {
  if (!t) return <span className="text-subtle">{DASH}</span>
  return (
    <span className={cn('relative whitespace-nowrap tabular-nums', className)}>
      <span aria-hidden>↓ </span>
      <span className="sr-only">Download </span>
      {formatBytes(t.rx_bytes)}
      <span aria-hidden className="text-subtle">
        {' '}
        ↑{' '}
      </span>
      <span className="sr-only">, upload </span>
      <span className="text-muted">{formatBytes(t.tx_bytes)}</span>
    </span>
  )
}

/** Radio-style range switch (same look as the metric RangePicker). */
export function RangeSwitch<T extends string>({
  value,
  options,
  onChange,
  label,
}: {
  value: T
  options: { value: T; label: string }[]
  onChange: (v: T) => void
  label: string
}) {
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex rounded-md border border-border-strong p-0.5">
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          onClick={() => onChange(o.value)}
          className={
            value === o.value
              ? 'h-6 rounded-sm bg-surface-3 px-2 text-xs font-medium text-text'
              : 'h-6 rounded-sm px-2 text-xs text-muted hover:text-text'
          }
        >
          {o.label}
        </button>
      ))}
    </div>
  )
}

/** An info button that opens a short explanation (reachable by keyboard and touch, unlike a hover tooltip). */
export function HelpPopover({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Popover
      title={title}
      align="end"
      trigger={
        <button
          type="button"
          aria-label={`About: ${title}`}
          className="inline-flex size-7 items-center justify-center rounded-md text-subtle transition-colors duration-[120ms] hover:bg-surface-2 hover:text-text [&_svg]:size-4"
        >
          <Info aria-hidden />
        </button>
      }
    >
      <p className="px-3 py-2 text-sm text-muted">{children}</p>
    </Popover>
  )
}

function Figure({ label, t }: { label: string; t: DataTotals | null }) {
  return (
    <div className="rounded-md border border-border px-3 py-2">
      <div className="text-xs font-medium uppercase tracking-[0.04em] text-muted">{label}</div>
      <div className="mt-0.5 text-lg font-semibold">{t ? formatBytes(totalBytes(t)) : DASH}</div>
      <div className="text-xs text-muted">
        <DownUp t={t} />
      </div>
    </div>
  )
}

// ---- Daily bar chart ---------------------------------------------------------------------------------------------

const SERIES = [
  { key: 'rx', label: 'Download', slot: 1 },
  { key: 'tx', label: 'Upload', slot: 2 },
] as const

/**
 * Download / upload per day: 2 series (legend + tooltip, text never in the series colour), one bytes axis,
 * thin bars with 4px rounded tops on one baseline, a 2px gap between neighbours. The numbers are also in the
 * "Daily numbers" table under it.
 */
export function DailyUsageChart({ days, height = 200 }: { days: DayUsage[]; height?: number }) {
  const rows = chartRows(days)
  const withData = days.filter((d) => d.rx_bytes !== null)
  const sum = (k: 'rx_bytes' | 'tx_bytes') => withData.reduce((a, d) => a + (d[k] ?? 0), 0)
  if (withData.length === 0)
    return (
      <div className="flex items-center justify-center text-sm text-subtle" style={{ height }}>
        No data in this period
      </div>
    )
  return (
    <div>
      <div className="mb-2 flex flex-wrap gap-x-4 gap-y-1" aria-hidden>
        {SERIES.map((s) => (
          <span key={s.key} className="inline-flex items-center gap-1.5 text-xs text-muted">
            <span className="size-2.5 rounded-sm" style={{ background: `var(--chart-${s.slot})` }} />
            {s.label}
          </span>
        ))}
      </div>
      <div
        style={{ height }}
        role="img"
        aria-label={`Data used per day over ${days.length} days: ${formatBytes(sum('rx_bytes'))} downloaded, ${formatBytes(sum('tx_bytes'))} uploaded. The daily numbers are in the table below.`}
      >
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={rows} margin={{ top: 4, right: 8, bottom: 0, left: 0 }} barGap={2} barCategoryGap="18%">
            <CartesianGrid stroke="var(--border)" vertical={false} />
            <XAxis
              dataKey="label"
              tick={{ fill: 'var(--text-subtle)', fontSize: 12 }}
              tickLine={false}
              axisLine={{ stroke: 'var(--border)' }}
              minTickGap={24}
              interval="preserveStartEnd"
            />
            <YAxis
              width={72}
              tickFormatter={formatAxisBytes}
              tick={{ fill: 'var(--text-subtle)', fontSize: 12 }}
              tickLine={false}
              axisLine={false}
              domain={[0, 'auto']}
            />
            <RTooltip
              cursor={{ fill: 'var(--surface-2)' }}
              content={({ active, payload }) => {
                if (!active || !payload?.length) return null
                const row = payload[0].payload as (typeof rows)[number]
                return (
                  <div className="rounded-md border border-border bg-surface px-2.5 py-1.5 text-xs shadow-pop">
                    <div className="mb-1 text-subtle">{dayLabel(row.day)}</div>
                    {SERIES.map((s) => (
                      <div key={s.key} className="flex items-center gap-2">
                        <span className="size-2.5 rounded-sm" style={{ background: `var(--chart-${s.slot})` }} />
                        <span className="text-muted">{s.label}</span>
                        <span className="ml-auto pl-3 font-medium text-text">{formatBytes(row[s.key])}</span>
                      </div>
                    ))}
                  </div>
                )
              }}
            />
            {SERIES.map((s) => (
              <Bar
                key={s.key}
                dataKey={s.key}
                name={s.label}
                fill={`var(--chart-${s.slot})`}
                radius={[4, 4, 0, 0]}
                maxBarSize={24}
                isAnimationActive={false}
              />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

function DailyTable({ days }: { days: DayUsage[] }) {
  return (
    <details className="mt-3 text-sm">
      <summary className="cursor-pointer select-none text-muted hover:text-text">Daily numbers</summary>
      {/* Focusable, so the scrolling list can be scrolled with the keyboard too. */}
      <div tabIndex={0} role="region" aria-label="Daily numbers" className="mt-2 max-h-64 overflow-auto rounded-md border border-border">
        <table className="w-full border-collapse text-sm">
          <caption className="sr-only">Data used per day</caption>
          <thead>
            <tr className="bg-surface-2 text-xs text-muted">
              <th scope="col" className="h-8 px-3 text-left font-medium">Day</th>
              <th scope="col" className="px-3 text-right font-medium">Download</th>
              <th scope="col" className="px-3 text-right font-medium">Upload</th>
            </tr>
          </thead>
          <tbody>
            {[...days].reverse().map((d) => (
              <tr key={d.day} className="border-t border-border">
                <td className="h-8 px-3">{dayLabel(d.day, true)}</td>
                <td className="px-3 text-right tabular-nums">{d.rx_bytes === null ? <span className="text-subtle">No data</span> : formatBytes(d.rx_bytes)}</td>
                <td className="px-3 text-right tabular-nums">{d.tx_bytes === null ? <span className="text-subtle">{DASH}</span> : formatBytes(d.tx_bytes)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  )
}

// ---- Device page: "Data used" + "Sites" ------------------------------------------------------------------------

export function DataUsageSection({ d }: { d: DeviceDetail }) {
  const [range, setRange] = useState<UsageRange>('30d')
  const q = useDeviceDataUsage(d.id, range)
  const data = q.data
  // A new PC has data only since a few days: its "7 days" / "30 days" say "Since 28 Sep" instead.
  const today = data ? istDay(data.as_of) : ''
  const firstDay = data?.first_day ?? null
  const rangeLabel = periodLabel(range, firstDay, today)
  const shortNote = data ? shortHistoryNote(firstDay, today) : null
  type CardRow = NonNullable<typeof data>['cards'][number]
  const cols: Column<CardRow>[] = [
    { key: 'if', header: 'Network card', sort: (c) => c.interface, cell: (c) => <span className="text-text">{c.interface}</span> },
    {
      key: 'net',
      header: 'Network',
      cell: (c) =>
        c.cidr ? (
          <span className="flex flex-wrap items-center gap-1.5">
            <Mono>{c.ip ?? c.cidr}</Mono>
            {c.purpose ? <StatusBadge status={purposeStatus(c.purpose)} /> : null}
          </span>
        ) : c.ip ? (
          <span className="flex flex-wrap items-center gap-1.5">
            <Mono>{c.ip}</Mono>
            <span className="text-xs text-subtle">not in a known network</span>
          </span>
        ) : (
          <span className="text-subtle">No IPv4 address</span>
        ),
    },
    { key: 'today', header: 'Today', align: 'right', sortDescFirst: true, sort: (c) => totalBytes(c.today), cell: (c) => <DownUp t={c.today} /> },
    {
      key: 'total',
      header: rangeLabel,
      align: 'right',
      sort: (c) => totalBytes(c.total),
      cell: (c) => <DownUp t={c.total} />,
    },
  ]

  return (
    <Card>
      <CardHeader
        title="Data used"
        description="All traffic of this device's network cards, per IST day"
        actions={
          <>
            <HelpPopover title="What is counted">{DATA_USED_HINT}</HelpPopover>
            <RangeSwitch
              label="Chart period"
              value={range}
              onChange={setRange}
              options={[
                { value: '7d', label: '7 days' },
                { value: '30d', label: '30 days' },
              ]}
            />
          </>
        }
      />
      {q.isError && !data ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : !data ? (
        <CardBody className="flex flex-col gap-3">
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-48 w-full" />
        </CardBody>
      ) : data.source === 'none' ? (
        <EmptyState icon={<Info />} title="No data used yet">
          {noCountersText(d)}
        </EmptyState>
      ) : (
        <>
          <CardBody className="flex flex-col gap-4">
            {/* A PC with under 7 days of data: one "Since …" tile, not two identical ones. */}
            <div className={cn('grid grid-cols-1 gap-3', periodRanges(firstDay, today).length === 2 ? 'sm:grid-cols-3' : 'sm:grid-cols-2')}>
              <Figure label="Today" t={data.today} />
              {periodRanges(firstDay, today).map((r) => (
                <Figure key={r} label={periodLabel(r, firstDay, today)} t={r === '7d' ? data.last_7d : data.last_30d} />
              ))}
            </div>
            {shortNote ? <p className="-mt-2 text-xs text-subtle">{shortNote}</p> : null}
            {data.purposes.length > 0 ? (
              <p className="text-sm text-muted">
                <span className="text-subtle">{rangeLabel} by network: </span>
                <PurposeSplit purposes={data.purposes} empty={DASH} />
                {data.purposes.some((p) => p.purpose === 'trading') ? (
                  <span className="text-subtle"> · trading networks carry market data, not internet</span>
                ) : null}
              </p>
            ) : null}
            <div>
              <DailyUsageChart days={data.days} />
              <DailyTable days={data.days} />
            </div>
            <p className="text-xs text-subtle">
              {data.updated_at ? `Worked out ${relativeTime(data.updated_at)} (every 15 minutes). ` : null}
              Exact internet use per website: see Sites below.
            </p>
          </CardBody>
          <DataTable caption="Data used per network card" rows={data.cards} columns={cols} rowKey={(c) => c.interface} />
        </>
      )}
    </Card>
  )
}

/** Site table columns shared by the device page and the Internet usage page. */
function siteColumns<T extends SiteUsage>(extra: Column<T>[] = []): Column<T>[] {
  return [
    {
      key: 'site',
      header: 'Site',
      sticky: true,
      sort: (s) => siteLabel(s.site),
      cell: (s) => {
        const detail = siteDetail(s)
        return (
          <span className="flex min-w-0 max-w-[18rem] flex-col">
            <span className={cn('truncate', isSpecialSite(s.site) ? 'text-muted' : 'font-medium text-text')} title={siteLabel(s.site)}>
              {siteLabel(s.site)}
            </span>
            {detail ? <span className="truncate text-xs text-subtle">{detail}</span> : null}
          </span>
        )
      },
    },
    { key: 'rx', header: 'Download', align: 'right', sortDescFirst: true, sort: (s) => s.rx_bytes, cell: (s) => <span className="tabular-nums">{formatBytes(s.rx_bytes)}</span> },
    { key: 'tx', header: 'Upload', align: 'right', sortDescFirst: true, sort: (s) => s.tx_bytes, cell: (s) => <span className="tabular-nums text-muted">{formatBytes(s.tx_bytes)}</span> },
    ...extra,
    {
      key: 'sessions',
      header: 'Connections',
      align: 'right',
      sort: (s) => s.sessions,
      cell: (s) => <span className="tabular-nums text-muted">{s.sessions.toLocaleString('en-IN')}</span>,
      hideBelow: 'md',
    },
    {
      key: 'share',
      header: 'Share',
      align: 'right',
      sort: (s) => s.share_pct,
      cell: (s) => (
        <span className="inline-flex items-center justify-end gap-2">
          <span className="h-1.5 w-16 overflow-hidden rounded-full bg-surface-3" aria-hidden>
            <span className="block h-full rounded-full bg-[var(--chart-1)]" style={{ width: `${Math.min(100, s.share_pct)}%` }} />
          </span>
          <span className="w-12 tabular-nums">{s.share_pct.toFixed(s.share_pct < 10 ? 1 : 0)}%</span>
        </span>
      ),
    },
  ]
}

function SitesFooter({ data }: { data: { last_log_at: string | null; more: number; source: string } }) {
  return (
    <p className="border-t border-border px-4 py-2 text-xs text-subtle">
      {data.more > 0 ? `${data.more} smaller ${data.more === 1 ? 'site is' : 'sites are'} not listed (included in the totals). ` : null}
      {data.source === 'demo'
        ? 'Demo numbers.'
        : data.last_log_at
          ? `Firewall logs counted up to ${relativeTime(data.last_log_at)} (${absoluteTime(data.last_log_at)}).`
          : null}
    </p>
  )
}

/** Where the per-site numbers come from and how to turn them on (no firewall logs yet). */
export function SitesSetupState() {
  return (
    <EmptyState icon={<Globe />} title="No firewall traffic logs yet">
      {SITES_SETUP}
    </EmptyState>
  )
}

export function DeviceSitesCard({ d }: { d: DeviceDetail }) {
  const [range, setRange] = useState<SiteRange>('today')
  const q = useDeviceSites(d.id, range)
  const data: DeviceSites | undefined = q.data
  return (
    <Card>
      <CardHeader
        title="Sites"
        description="Internet use per website or service, from the firewall's traffic logs"
        actions={
          <>
            <HelpPopover title="Where this comes from">{SITES_HINT}</HelpPopover>
            <RangeSwitch label="Sites period" value={range} onChange={setRange} options={SITE_RANGES} />
          </>
        }
      />
      {q.isError && !data ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : !data ? (
        <CardBody>
          <Skeleton className="h-32 w-full" />
        </CardBody>
      ) : data.source === 'none' ? (
        <SitesSetupState />
      ) : (
        <>
          {data.items.length > 0 ? (
            <div className="flex flex-wrap gap-x-4 gap-y-1 border-b border-border px-4 py-2 text-sm">
              <span className="text-muted">
                {RANGE_LABEL[range]} through the firewall: <DownUp t={data.total} className="text-text" />
              </span>
            </div>
          ) : null}
          <DataTable
            caption={`Sites used by ${d.hostname}`}
            rows={data.items}
            columns={siteColumns<SiteUsage>()}
            rowKey={(s) => s.site}
            initialSort={{ key: 'rx', dir: 'desc' }}
            empty={
              <EmptyState title="No internet traffic in this period">
                The firewall logs have no connections from {d.hostname} for {RANGE_LABEL[range].toLowerCase()}. Devices only on the trading LAN
                or traffic inside the same LAN never pass the firewall.
              </EmptyState>
            }
          />
          <SitesFooter data={data} />
        </>
      )}
    </Card>
  )
}

/** The fleet site table (Internet usage page): the top devices per site link to them. */
export function FleetSitesTable({ items, loading }: { items: FleetSite[] | undefined; loading?: boolean }) {
  const extra: Column<FleetSite>[] = [
    {
      key: 'devices',
      header: 'Top devices',
      cell: (s) => (
        <span className="flex max-w-[20rem] flex-wrap gap-x-2 gap-y-0.5">
          {s.top_devices.map((x, i) =>
            x.device_id ? (
              <Link
                key={i}
                to={`/devices/${x.device_id}?tab=network`}
                onClick={(e) => e.stopPropagation()}
                className="font-mono text-[12.5px] text-link hover:underline"
              >
                {x.hostname}
              </Link>
            ) : (
              <span key={i} className="font-mono text-[12.5px] text-muted" title="No device in Orbit has this IP address">
                {x.ip}
              </span>
            ),
          )}
          {s.devices > s.top_devices.length ? <span className="text-xs text-subtle">+{s.devices - s.top_devices.length} more</span> : null}
        </span>
      ),
    },
  ]
  return (
    <DataTable
      caption="Top sites"
      rows={items}
      loading={loading}
      columns={siteColumns<FleetSite>(extra)}
      rowKey={(s) => s.site}
      initialSort={{ key: 'rx', dir: 'desc' }}
      empty={<EmptyState title="No internet traffic in this period" />}
    />
  )
}

// ---- Overview: top data users today ------------------------------------------------------------------------------

export function TopDataUsersCard({ className }: { className?: string }) {
  const q = useTopDataUsers('today', 'pcs', 5)
  const data = q.data
  return (
    <Card className={className}>
      <CardHeader
        title="Top data users today"
        description="PCs by all traffic of their network cards"
        actions={
          <>
            <HelpPopover title="What is counted">{DATA_USED_HINT}</HelpPopover>
            <Link to="/devices?sort=data_today" className="inline-flex items-center gap-1 text-sm font-medium text-link hover:underline">
              All devices <ArrowRight className="size-3.5" aria-hidden />
            </Link>
          </>
        }
      />
      {q.isError && !data ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : !data ? (
        <div className="flex flex-col gap-3 p-4">
          {Array.from({ length: 5 }).map((_, i) => (
            <Skeleton key={i} className="w-full" />
          ))}
        </div>
      ) : data.items.length === 0 ? (
        <EmptyState icon={<Info />} title="No numbers yet today">
          Orbit adds up each PC's network cards every 15 minutes from the Orbit agent data.
        </EmptyState>
      ) : (
        <ol className="flex flex-col">
          {data.items.map((u, i) => (
            <li key={u.device_id}>
              <Link
                to={`/devices/${u.device_id}?tab=network`}
                className="grid grid-cols-[1.5rem_minmax(0,1fr)_auto] items-center gap-x-3 px-4 py-2.5 transition-colors duration-[120ms] hover:bg-surface-2"
              >
                <span className="text-sm tabular-nums text-subtle">{i + 1}</span>
                <span className="min-w-0">
                  <span className="block truncate font-mono text-[12.5px] font-medium text-text">{u.hostname}</span>
                  <PcUserLine user={u.user_name} />
                  <span className="block truncate text-xs text-subtle">
                    {u.branch_name ? (u.room_name ? `${u.branch_name} → ${u.room_name}` : u.branch_name) : null}
                    {u.branch_name && u.purposes.some((p) => p.rx_bytes + p.tx_bytes > 0) ? ' · ' : null}
                    <PurposeSplit purposes={u.purposes} />
                  </span>
                </span>
                <span className="text-right text-sm" title={downUpLabel(u)}>
                  <DownUp t={u} />
                </span>
              </Link>
            </li>
          ))}
        </ol>
      )}
    </Card>
  )
}
