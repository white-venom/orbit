import { useEffect, useState, type ReactNode } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Cable, Check, Landmark, Minus, Pencil, Phone, Plus, Trash2, X } from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { CHECK_METHOD_LABEL, exchangeGroups, LINE_KIND_LABEL, marketHoursLabel, PAIR_ROLE_LABEL, pairStatus } from '@/lib/lines'
import { useLineMetrics, useLines, useTree } from '@/lib/queries'
import { formatBps, formatPct, relativeTime, absoluteTime, DASH } from '@/lib/format'
import { lineStatus, type StatusView } from '@/lib/status'
import { cn } from '@/lib/utils'
import type { Line, LineKind, LinePair, MetricRange, ProbeCheck, Segment } from '@/lib/types'
import { Card, CardBody } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { EmptyState, ErrorState, Freshness, KeyValue, PageHeader, Skeleton } from '@/components/ui/feedback'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { Mono } from '@/components/domain'
import { MetricChart, RangePicker } from '@/components/metric-chart'
import { ExportButton } from '@/components/export/export-button'
import { LineDialog, RemoveLineDialog } from './line-dialog'

const marketOpen: StatusView = { kind: 'info', label: 'Market open' }
const marketClosed: StatusView = { kind: 'unknown', label: 'Market closed' }

/** Check result with its meaning in visible words ("Inside OK", "Outside: not checked yet"), not only an icon. */
function Check3({ ok, label, words }: { ok: boolean | null; label: string; words?: [string, string, string] }) {
  const Icon = ok === null ? Minus : ok ? Check : X
  const [yes, no, none] = words ?? ['OK', 'failing', 'not checked yet']
  return (
    <span className={cn('inline-flex items-center gap-1 text-sm', ok === null ? 'text-subtle' : ok ? 'text-ok' : 'text-crit')}>
      <Icon className="size-3.5" aria-hidden />
      {label ? `${label} ` : ''}
      {ok === null ? none : ok ? yes : no}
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

function Metric({ value, label, warn }: { value: ReactNode; label: string; warn?: boolean }) {
  return (
    <div>
      <div className={cn('text-lg font-semibold', warn && 'text-warn')}>{value}</div>
      <div className="text-xs text-subtle">{label}</div>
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
            {[LINE_KIND_LABEL[l.kind], l.isp, l.speed_mbps ? `${l.speed_mbps} Mbps` : null, l.branch_name].filter(Boolean).join(' · ')}
          </div>
        </div>
        <StatusBadge status={lineStatus[l.state]} />
      </div>
      <div className="grid grid-cols-3 gap-2 text-center">
        <Metric value={l.latency_ms !== null ? Math.round(l.latency_ms) : DASH} label="ms ping" />
        <Metric value={formatPct(l.loss_pct, 1)} label="loss" warn={(l.loss_pct ?? 0) >= 2} />
        <Metric value={formatPct(l.uptime_pct_30d, 2)} label="uptime 30d" />
      </div>
      <div className="flex flex-col gap-2">
        <UsageBar label="Download" bps={l.rx_bps} speedMbps={l.speed_mbps} />
        <UsageBar label="Upload" bps={l.tx_bps} speedMbps={l.speed_mbps} />
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        {/* The words say what each check means; the tooltips only add how it is measured. */}
        <Tooltip content="Checked from inside the office: can the office reach the internet over this line?">
          <span>
            <Check3 ok={l.inside_ok} label="Inside" />
          </span>
        </Tooltip>
        <Tooltip content="Checked from outside the office (a branch PC tests the office's static IPs): can the internet reach the office?">
          <span>
            <Check3 ok={l.outside_ok} label="Outside" />
          </span>
        </Tooltip>
        {l.static_ip_checks.length > 0 ? (
          <span className="text-sm text-muted">
            {/* "0/5 reachable" would look like an outage when nothing was checked yet. */}
            {l.static_ip_checks.every((c) => c.outside_ok === null)
              ? `${l.static_ip_checks.length} static IPs, not checked yet`
              : `${l.static_ip_checks.filter((c) => c.outside_ok).length}/${l.static_ip_checks.length} static IPs reachable`}
          </span>
        ) : null}
      </div>
    </button>
  )
}

/** One trading line inside its member card: state, latency, loss and market-hours uptime. */
function ExchangeLineButton({ l, selected, onSelect }: { l: Line; selected: boolean; onSelect: () => void }) {
  const checks = l.probe_checks ?? []
  const answering = checks.filter((c) => c.ok).length
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      // A row inside its member card (no box in a box); the chosen line and a line that is down get an edge mark.
      className={cn(
        'flex flex-col gap-2.5 border-l-[3px] px-4 py-3 text-left transition-colors duration-[120ms] last:rounded-b-lg hover:bg-surface-2',
        selected ? 'border-l-primary bg-surface-2' : l.state === 'down' ? 'border-l-crit-dot' : 'border-l-transparent',
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="truncate text-base font-medium">{l.name}</div>
          <div className="text-xs text-subtle">
            {[l.pair_role ? PAIR_ROLE_LABEL[l.pair_role] : null, l.isp || null].filter(Boolean).join(' · ') || 'Provider not set'}
          </div>
        </div>
        <StatusBadge status={lineStatus[l.state]} />
      </div>
      <div className="grid grid-cols-2 gap-2 text-center sm:grid-cols-4">
        <Metric
          value={l.latency_ms !== null ? l.latency_ms.toFixed(1) : DASH}
          label="ms ping"
          warn={l.latency_ms !== null && l.latency_ms > (l.latency_threshold_ms ?? 50)}
        />
        <Metric value={formatPct(l.loss_pct, 1)} label="loss" warn={(l.loss_pct ?? 0) > 2} />
        <Metric value={formatPct(l.market_uptime_today_pct, 2)} label="uptime today" />
        <Metric value={formatPct(l.market_uptime_30d_pct, 2)} label="uptime 30d" />
      </div>
      <div className="text-xs text-subtle">
        {checks.length === 0
          ? 'No gateway IPs to ping yet'
          : checks.every((c) => c.ok === null)
            ? `${checks.length} gateway IPs, no data yet`
            : `${answering}/${checks.length} gateway IPs answering`}
      </div>
    </button>
  )
}

function PairCard({
  pair,
  lines,
  selectedId,
  onSelect,
}: {
  pair: LinePair | null
  lines: Line[]
  selectedId: number | undefined
  onSelect: (id: number) => void
}) {
  const open = pair ? pair.market_open : lines.some((l) => l.market_open)
  const hours = lines[0]?.market_hours
  const title = pair ? pair.group : 'Other trading lines'
  const segments = pair ? pair.segments : [...new Set(lines.flatMap((l) => l.segments ?? []))]
  return (
    <section className="flex flex-col rounded-lg border border-border bg-surface" aria-label={`${title} trading lines`}>
      <div className="flex flex-wrap items-start justify-between gap-2 border-b border-border px-4 py-3">
        <div className="min-w-0">
          <h3 className="text-md font-semibold">{title}</h3>
          {pair ? <p className="text-xs text-subtle">{pair.label}</p> : null}
          <SegmentChips segments={segments} />
          {hours ? <p className="text-xs text-subtle">Market hours {marketHoursLabel(hours)}</p> : null}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {pair ? <StatusBadge status={pairStatus[pair.state]} /> : null}
          <StatusBadge status={open ? marketOpen : marketClosed} />
        </div>
      </div>
      {pair && (pair.state === 'backup' || pair.state === 'lost' || pair.state === 'degraded') ? (
        <p className={cn('border-b border-border px-4 py-2 text-sm font-medium', pair.state === 'lost' ? 'bg-crit-soft text-crit' : 'bg-warn-soft text-warn')}>
          {pair.title}
        </p>
      ) : null}
      <div className="flex flex-col divide-y divide-border">
        {lines.map((l) => (
          <ExchangeLineButton key={l.id} l={l} selected={selectedId === l.id} onSelect={() => onSelect(l.id)} />
        ))}
      </div>
    </section>
  )
}

/** The exchange segments a line carries, as neutral chips (a fact, not a status). */
function SegmentChips({ segments }: { segments: Segment[] }) {
  if (segments.length === 0) return null
  return (
    <ul className="my-1 flex flex-wrap gap-1" aria-label="Segments">
      {segments.map((s) => (
        <li key={s} className="rounded-sm border border-border-strong px-1.5 text-xs font-medium text-muted">
          {s}
        </li>
      ))}
    </ul>
  )
}

function probeWords(c: ProbeCheck): [boolean | null, string] {
  if (c.ok === null) return [null, 'No data yet']
  return c.ok ? [true, 'Answering'] : [false, 'Not answering']
}

const SOURCE_LABEL: Record<NonNullable<ProbeCheck['source']>, string> = {
  server: 'Pinged by the Orbit server',
  agent: 'Pinged by the checker PC',
  demo: 'Demo data',
}

function ExchangeFacts({ l }: { l: Line }) {
  const checks = l.probe_checks ?? []
  const ips = [...new Set([...(l.probe_ips ?? []), ...checks.map((c) => c.ip)])]
  return (
    <div className="flex flex-col gap-4">
      <KeyValue
        items={[
          ['Member', l.member || <span className="text-subtle">Not set</span>],
          ['Segments', l.segments?.length ? l.segments.join(', ') : DASH],
          ['Provider', l.isp || DASH],
          [
            'Checked from',
            l.check_method === 'server'
              ? CHECK_METHOD_LABEL.server
              : (l.check_device_name ?? <span className="text-subtle">No checker PC chosen</span>),
            l.check_method !== 'server' && !!l.check_device_name,
          ],
          ['Role in pair', l.pair_role ? PAIR_ROLE_LABEL[l.pair_role] : <span className="text-subtle">Not set</span>],
          ['Market hours', `${marketHoursLabel(l.market_hours)}${l.market_hours_custom ? '' : ' (segments default)'}`],
          ['Latency limit', `${l.latency_threshold_ms ?? 50} ms`],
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
          ['Firewall port', l.firewall_port ?? <span className="font-sans text-subtle">Not linked to a firewall</span>, true],
          ['Last change', l.last_change_at ? absoluteTime(l.last_change_at) : <span className="text-subtle">None recorded yet</span>],
        ]}
      />
      {ips.length === 0 ? (
        <p className="text-sm text-subtle">No gateway IPs saved, so there is nothing to ping. Add them with Edit.</p>
      ) : (
        <div>
          <h3 className="mb-2 text-sm font-medium text-muted">Gateway IPs (pinged every 30 seconds)</h3>
          <ul className="flex flex-col gap-1">
            {ips.map((ip) => {
              const c = checks.find((x) => x.ip === ip) ?? { ip, ok: null, latency_ms: null, max_ms: null, loss_pct: null, source: null }
              const [ok, word] = probeWords(c)
              return (
                <li key={ip} className="flex flex-col gap-0.5 rounded-md bg-surface-2 px-2.5 py-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <Mono>{ip}</Mono>
                    <Check3 ok={ok} label="" words={[word, word, word]} />
                  </div>
                  {c.ok !== null ? (
                    <div className="flex flex-wrap justify-between gap-x-3 text-xs text-subtle">
                      <span>
                        {c.latency_ms !== null ? `${c.latency_ms.toFixed(1)} ms avg` : 'No reply'}
                        {c.max_ms !== null ? ` · ${c.max_ms.toFixed(1)} ms max` : ''}
                        {c.loss_pct !== null ? ` · ${c.loss_pct.toFixed(1)}% loss` : ''}
                      </span>
                      {c.source ? <span>{SOURCE_LABEL[c.source]}</span> : null}
                    </div>
                  ) : null}
                </li>
              )
            })}
          </ul>
        </div>
      )}
    </div>
  )
}

function InternetFacts({ l }: { l: Line }) {
  const staticIps = [...new Set([...l.static_ips, ...l.static_ip_checks.map((c) => c.ip)])]
  return (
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
          ['Firewall port', l.firewall_port ?? <span className="font-sans text-subtle">Not linked to a firewall</span>, true],
          ['Last change', l.last_change_at ? absoluteTime(l.last_change_at) : <span className="text-subtle">None recorded yet</span>],
        ]}
      />
      {staticIps.length === 0 ? (
        <p className="text-sm text-subtle">No static IPs saved, so the outside check has nothing to test. Add them with Edit.</p>
      ) : (
        <div>
          <h3 className="mb-2 text-sm font-medium text-muted">Static IPs (checked from outside)</h3>
          <ul className="flex flex-col gap-1">
            {staticIps.map((ip) => {
              // Every saved IP is listed, also before its first outside check.
              const c = l.static_ip_checks.find((x) => x.ip === ip)
              return (
                <li key={ip} className="flex items-center justify-between gap-2 rounded-md bg-surface-2 px-2.5 py-1.5">
                  <Mono>{ip}</Mono>
                  <span className="flex items-center gap-2">
                    {c?.latency_ms != null ? <span className="text-xs text-subtle">{Math.round(c.latency_ms)} ms</span> : null}
                    <Check3 ok={c?.outside_ok ?? null} label="" words={['Reachable', 'Unreachable', 'Not checked yet']} />
                  </span>
                </li>
              )
            })}
          </ul>
        </div>
      )}
    </div>
  )
}

function LineDetail({ l, onEdit, onRemove }: { l: Line; onEdit?: () => void; onRemove?: () => void }) {
  const [range, setRange] = useState<MetricRange>('24h')
  const isExchange = l.kind === 'exchange'
  const latency = useLineMetrics(l.id, 'latency', range)
  const loss = useLineMetrics(l.id, 'loss', range)
  const rx = useLineMetrics(l.id, 'rx', range)
  const tx = useLineMetrics(l.id, 'tx', range)
  return (
    <Card>
      <div className="flex min-h-11 flex-wrap items-center justify-between gap-x-3 gap-y-2 border-b border-border px-4 py-2">
        <div className="min-w-0">
          <h2 className="truncate text-md font-medium">{l.name}</h2>
          <p className="text-xs text-subtle">
            {l.last_change_at ? `Status last changed ${relativeTime(l.last_change_at)}` : 'No status change recorded yet'}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <RangePicker value={range} onChange={setRange} />
          {onEdit ? (
            <Button size="sm" icon={<Pencil />} onClick={onEdit} aria-label={`Edit ${l.name}`}>
              Edit
            </Button>
          ) : null}
          {onRemove ? (
            <Button size="sm" variant="danger" icon={<Trash2 />} onClick={onRemove} aria-label={`Remove ${l.name}`}>
              Remove
            </Button>
          ) : null}
        </div>
      </div>
      <CardBody className="grid grid-cols-1 gap-6 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <div>
            <h3 className="mb-2 text-sm font-medium text-muted">{isExchange ? 'Latency (first gateway IP)' : 'Latency'}</h3>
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
        {isExchange ? <ExchangeFacts l={l} /> : <InternetFacts l={l} />}
      </CardBody>
    </Card>
  )
}

function SectionHeader({ id, title, description, action }: { id: string; title: string; description: string; action?: ReactNode }) {
  return (
    <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
      <div className="min-w-0">
        <h2 id={id} className="text-lg font-semibold">
          {title}
        </h2>
        <p className="text-sm text-muted">{description}</p>
      </div>
      {action}
    </div>
  )
}

export function LinesPage() {
  const lines = useLines()
  const tree = useTree()
  const { can } = useAuth()
  const canManage = can('devices.manage')
  // The firewall picker in the line dialog needs the firewall list (and the right to see it).
  const firewalls = useQuery({ queryKey: ['firewalls'], queryFn: api.firewalls, enabled: canManage && can('firewalls.view') })
  const [selectedId, setSelectedId] = useState<number | null>(null)
  // Networks → "Add it as an internet line" opens Add line here with the IP (and name) filled in
  // (/lines?add=internet&ip=…&name=…); the query is dropped from the address once read.
  const [params, setParams] = useSearchParams()
  const addParam = canManage ? params.get('add') : null
  const [editing, setEditing] = useState<Line | LineKind | null>(() =>
    addParam ? (addParam === 'broadband' ? 'broadband' : 'internet') : null,
  )
  const [prefill, setPrefill] = useState<{ name?: string; staticIps?: string } | undefined>(() => {
    if (!addParam) return undefined
    const ip = params.get('ip') ?? ''
    const name = params.get('name') ?? ''
    return { ...(ip ? { staticIps: ip } : {}), ...(name ? { name } : {}) }
  })
  const [removing, setRemoving] = useState<Line | null>(null)
  useEffect(() => {
    if (params.has('add')) setParams({}, { replace: true })
  }, [params, setParams])
  const items = lines.data?.items
  const groups = exchangeGroups(items ?? [], lines.data?.pairs)
  const internet = (items ?? []).filter((l) => l.kind !== 'exchange')
  // Same order as on screen, so the first card is the one selected by default.
  const ordered = [...groups.flatMap((g) => g.lines), ...internet]
  const selected = ordered.find((l) => l.id === selectedId) ?? ordered[0] ?? null
  const addButton = (kind: LineKind, label: string) =>
    canManage ? (
      <Button variant={kind === 'exchange' ? 'primary' : 'secondary'} icon={<Plus />} onClick={() => setEditing(kind)}>
        {label}
      </Button>
    ) : null

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Lines"
        description="Trading lines to members and exchanges (NSE, BSE, MCX) and internet lines. Trading lines count failures and uptime inside market hours."
        actions={
          <>
            <Freshness asOf={lines.data?.as_of} onRefresh={() => void lines.refetch()} refreshing={lines.isFetching} />
            <ExportButton page="lines" />
          </>
        }
      />
      {lines.isError && !lines.data ? (
        <Card>
          <ErrorState error={lines.error} onRetry={() => void lines.refetch()} />
        </Card>
      ) : !items ? (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
          {Array.from({ length: 6 }).map((_, i) => (
            <Skeleton key={i} className="h-56" />
          ))}
        </div>
      ) : (
        <>
          <section aria-labelledby="trading-lines-heading">
            <SectionHeader
              id="trading-lines-heading"
              title="Trading lines"
              description="Per trading member: its provider lines and the segments they carry. Pinged every 30 seconds; times in IST."
              action={addButton('exchange', 'Add trading line')}
            />
            {groups.length === 0 ? (
              <Card>
                <EmptyState icon={<Landmark />} title="No trading lines added yet" action={addButton('exchange', 'Add trading line')}>
                  {canManage
                    ? 'Add each line to a trading member or exchange with its provider, segments and gateway IPs. A PC on the trading network pings them; Orbit shows latency, loss and uptime during market hours.'
                    : 'An admin adds the trading lines here.'}
                </EmptyState>
              </Card>
            ) : (
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
                {groups.map((g) => (
                  <PairCard
                    key={g.pair?.group ?? 'other'}
                    pair={g.pair}
                    lines={g.lines}
                    selectedId={selected?.id}
                    onSelect={setSelectedId}
                  />
                ))}
              </div>
            )}
          </section>

          <section aria-labelledby="internet-lines-heading" className="mt-6">
            <SectionHeader
              id="internet-lines-heading"
              title="Internet lines"
              description="Leased lines and broadband, checked from inside and outside the office."
              action={addButton('internet', 'Add internet line')}
            />
            {internet.length === 0 ? (
              <Card>
                <EmptyState icon={<Cable />} title="No internet lines added yet" action={addButton('internet', 'Add internet line')}>
                  {canManage
                    ? 'Add each leased line and broadband connection with its provider and static IPs. Orbit then checks it from inside and outside the office.'
                    : 'An admin adds the leased lines and broadband connections here.'}
                </EmptyState>
              </Card>
            ) : (
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-5">
                {internet.map((l) => (
                  <LineCard key={l.id} l={l} selected={selected?.id === l.id} onSelect={() => setSelectedId(l.id)} />
                ))}
              </div>
            )}
          </section>

          {selected ? (
            <div className="mt-6">
              <LineDetail
                key={selected.id}
                l={selected}
                onEdit={canManage ? () => setEditing(selected) : undefined}
                onRemove={canManage ? () => setRemoving(selected) : undefined}
              />
            </div>
          ) : null}
        </>
      )}
      {editing ? (
        <LineDialog
          key={typeof editing === 'string' ? `new-${editing}` : editing.id}
          line={typeof editing === 'string' ? null : editing}
          kind={typeof editing === 'string' ? editing : undefined}
          branches={tree.data ?? []}
          firewalls={firewalls.data?.items ?? []}
          initial={typeof editing === 'string' ? prefill : undefined}
          onClose={() => {
            setEditing(null)
            setPrefill(undefined)
          }}
          onSaved={(l) => setSelectedId(l.id)}
        />
      ) : null}
      {removing ? (
        <RemoveLineDialog
          line={removing}
          onClose={() => {
            setRemoving(null)
            setSelectedId(null)
          }}
        />
      ) : null}
    </div>
  )
}
