import { useState } from 'react'
import { Check, Minus, Phone, X } from 'lucide-react'
import { useLineMetrics, useLines } from '@/lib/queries'
import { formatBps, formatPct, relativeTime, absoluteTime, DASH } from '@/lib/format'
import { lineStatus } from '@/lib/status'
import { cn } from '@/lib/utils'
import type { Line, MetricRange } from '@/lib/types'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { EmptyState, ErrorState, Freshness, KeyValue, PageHeader, Skeleton } from '@/components/ui/feedback'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { Mono } from '@/components/domain'
import { MetricChart, RangePicker } from '@/components/metric-chart'

function Check3({ ok, label }: { ok: boolean | null; label: string }) {
  const Icon = ok === null ? Minus : ok ? Check : X
  return (
    <span className={cn('inline-flex items-center gap-1 text-sm', ok === null ? 'text-subtle' : ok ? 'text-ok' : 'text-crit')}>
      <Icon className="size-3.5" aria-hidden />
      {label}
      <span className="sr-only">{ok === null ? 'no data' : ok ? 'OK' : 'failing'}</span>
    </span>
  )
}

function UsageBar({ bps, speedMbps, label }: { bps: number | null; speedMbps: number | null; label: string }) {
  const pct = bps !== null && speedMbps ? Math.min(100, (bps / (speedMbps * 1_000_000)) * 100) : null
  return (
    <div className="flex flex-col gap-1">
      <div className="flex justify-between text-xs">
        <span className="text-muted">{label}</span>
        <span className="text-text">
          {formatBps(bps)}
          {pct !== null ? <span className="text-subtle"> · {pct.toFixed(0)}%</span> : null}
        </span>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-surface-3">
        <div className={cn('h-full rounded-full', pct !== null && pct >= 90 ? 'bg-warn-dot' : 'bg-primary')} style={{ width: `${pct ?? 0}%` }} />
      </div>
    </div>
  )
}

function LineCard({ l, selected, onSelect }: { l: Line; selected: boolean; onSelect: () => void }) {
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      className={cn(
        'flex flex-col gap-3 rounded-lg border bg-surface p-4 text-left transition-colors duration-[120ms] hover:border-border-strong',
        selected ? 'border-primary shadow-[inset_0_0_0_1px_var(--primary)]' : 'border-border',
        l.state === 'down' && !selected && 'border-crit-dot',
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="truncate text-md font-medium">{l.name}</div>
          <div className="text-xs text-subtle">
            {l.kind === 'leased' ? 'Lease line' : 'Broadband'} · {l.isp}
            {l.speed_mbps ? ` · ${l.speed_mbps} Mbps` : ''}
            {l.branch_name ? ` · ${l.branch_name}` : ''}
          </div>
        </div>
        <StatusBadge status={lineStatus[l.state]} />
      </div>
      <div className="grid grid-cols-3 gap-2 text-center">
        <div>
          <div className="text-lg font-semibold">{l.latency_ms !== null ? Math.round(l.latency_ms) : DASH}</div>
          <div className="text-xs text-subtle">ms ping</div>
        </div>
        <div>
          <div className={cn('text-lg font-semibold', (l.loss_pct ?? 0) >= 2 && 'text-warn')}>{formatPct(l.loss_pct, 1)}</div>
          <div className="text-xs text-subtle">loss</div>
        </div>
        <div>
          <div className="text-lg font-semibold">{formatPct(l.uptime_pct_30d, 2)}</div>
          <div className="text-xs text-subtle">uptime 30d</div>
        </div>
      </div>
      <div className="flex flex-col gap-2">
        <UsageBar label="Download" bps={l.rx_bps} speedMbps={l.speed_mbps} />
        <UsageBar label="Upload" bps={l.tx_bps} speedMbps={l.speed_mbps} />
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 border-t border-border pt-2">
        <Tooltip content="Checked from inside the office">
          <span>
            <Check3 ok={l.inside_ok} label="Inside" />
          </span>
        </Tooltip>
        <Tooltip content="Checked from the outside cloud probe (is the office reachable from the internet?)">
          <span>
            <Check3 ok={l.outside_ok} label="Outside" />
          </span>
        </Tooltip>
        {l.static_ip_checks.length > 0 ? (
          <span className="text-sm text-muted">
            {l.static_ip_checks.filter((c) => c.outside_ok).length}/{l.static_ip_checks.length} static IPs reachable
          </span>
        ) : null}
      </div>
    </button>
  )
}

function LineDetail({ l }: { l: Line }) {
  const [range, setRange] = useState<MetricRange>('24h')
  const latency = useLineMetrics(l.id, 'latency', range)
  const loss = useLineMetrics(l.id, 'loss', range)
  const rx = useLineMetrics(l.id, 'rx', range)
  const tx = useLineMetrics(l.id, 'tx', range)
  return (
    <Card>
      <CardHeader title={l.name} description={`Last change ${relativeTime(l.last_change_at)}`} actions={<RangePicker value={range} onChange={setRange} />} />
      <CardBody className="grid grid-cols-1 gap-6 xl:grid-cols-[minmax(0,1fr)_320px]">
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <div>
            <h3 className="mb-2 text-sm font-medium text-muted">Latency</h3>
            <MetricChart range={range} series={[{ key: 'latency', label: 'Latency', data: latency.data, slot: 1 }]} />
          </div>
          <div>
            <h3 className="mb-2 text-sm font-medium text-muted">Packet loss</h3>
            <MetricChart range={range} series={[{ key: 'loss', label: 'Loss', data: loss.data, slot: 1 }]} />
          </div>
          <div className="lg:col-span-2">
            <h3 className="mb-2 text-sm font-medium text-muted">Bandwidth</h3>
            <MetricChart
              range={range}
              series={[
                { key: 'rx', label: 'Download', data: rx.data, slot: 1 },
                { key: 'tx', label: 'Upload', data: tx.data, slot: 2 },
              ]}
            />
          </div>
        </div>
        <div className="flex flex-col gap-4">
          <KeyValue
            items={[
              ['ISP', l.isp],
              ['Circuit ID', l.circuit_id ?? DASH, true],
              [
                'Support',
                l.support_phone ? (
                  <a href={`tel:${l.support_phone}`} className="inline-flex items-center gap-1 text-link hover:underline">
                    <Phone className="size-3.5" /> {l.support_phone}
                  </a>
                ) : (
                  DASH
                ),
              ],
              ['Gateway', l.gateway_ip ?? DASH, true],
              ['Firewall port', l.firewall_port ?? DASH, true],
              ['Last change', absoluteTime(l.last_change_at)],
            ]}
          />
          {l.static_ip_checks.length > 0 ? (
            <div>
              <h3 className="mb-2 text-sm font-medium text-muted">Static IPs (checked from outside)</h3>
              <ul className="flex flex-col gap-1">
                {l.static_ip_checks.map((c) => (
                  <li key={c.ip} className="flex items-center justify-between gap-2 rounded-md bg-surface-2 px-2.5 py-1.5">
                    <Mono>{c.ip}</Mono>
                    <span className="flex items-center gap-2">
                      {c.latency_ms !== null ? <span className="text-xs text-subtle">{Math.round(c.latency_ms)} ms</span> : null}
                      <Check3 ok={c.outside_ok} label={c.outside_ok === null ? 'No data' : c.outside_ok ? 'Reachable' : 'Unreachable'} />
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      </CardBody>
    </Card>
  )
}

export function LinesPage() {
  const lines = useLines()
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const items = lines.data?.items
  const selected = items?.find((l) => l.id === selectedId) ?? items?.[0] ?? null

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Lines"
        description="Leased lines and broadband, checked from inside and outside."
        actions={<Freshness asOf={lines.data?.as_of} onRefresh={() => void lines.refetch()} refreshing={lines.isFetching} />}
      />
      {lines.isError && !lines.data ? (
        <Card>
          <ErrorState error={lines.error} onRetry={() => void lines.refetch()} />
        </Card>
      ) : !items ? (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-5">
          {Array.from({ length: 5 }).map((_, i) => (
            <Skeleton key={i} className="h-56" />
          ))}
        </div>
      ) : items.length === 0 ? (
        <Card>
          <EmptyState title="No lines added yet" />
        </Card>
      ) : (
        <>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-5">
            {items.map((l) => (
              <LineCard key={l.id} l={l} selected={selected?.id === l.id} onSelect={() => setSelectedId(l.id)} />
            ))}
          </div>
          {selected ? (
            <div className="mt-4">
              <LineDetail key={selected.id} l={selected} />
            </div>
          ) : null}
        </>
      )}
    </div>
  )
}
