// Lines: trading lines (grouped in pairs, with gateway IP checks) and internet lines (leased lines, broadband).
import { api } from '@/lib/api'
import { formatPct } from '@/lib/format'
import { CHECK_METHOD_LABEL, exchangeGroups, LINE_KIND_LABEL, marketHoursLabel, PAIR_ROLE_LABEL, pairStatus } from '@/lib/lines'
import { lineStatus } from '@/lib/status'
import type { Line, LineList, MetricSeries } from '@/lib/types'
import { custom, defineSpec, mono, num, section, status, text, time } from '../fields'

interface ProbeRow {
  line: string
  ip: string
  ok: boolean | null
  latency: number | null
  max: number | null
  loss: number | null
}

interface StaticRow {
  line: string
  ip: string
  ok: boolean | null
  latency: number | null
}

interface TradingRow {
  line: Line
  group: string
  pairState: string | null
}

const ms = (v: number | null | undefined, digits = 1) => (v === null || v === undefined ? null : `${v.toFixed(digits)} ms`)
const pct1 = (v: number | null | undefined) => formatPct(v, 1)

function tradingRows(d: LineList): TradingRow[] {
  return exchangeGroups(d.items, d.pairs).flatMap((g) =>
    g.lines.map((line) => ({ line, group: g.pair?.group ?? 'Other trading lines', pairState: g.pair ? pairStatus[g.pair.state].label : null })),
  )
}

function probeRows(d: LineList): ProbeRow[] {
  return tradingRows(d).flatMap(({ line }) => {
    const checks = line.probe_checks ?? []
    const ips = [...new Set([...(line.probe_ips ?? []), ...checks.map((c) => c.ip)])]
    return ips.map((ip) => {
      const c = checks.find((x) => x.ip === ip)
      return { line: line.name, ip, ok: c?.ok ?? null, latency: c?.latency_ms ?? null, max: c?.max_ms ?? null, loss: c?.loss_pct ?? null }
    })
  })
}

function staticRows(lines: Line[]): StaticRow[] {
  return lines.flatMap((l) => {
    const ips = [...new Set([...l.static_ips, ...l.static_ip_checks.map((c) => c.ip)])]
    return ips.map((ip) => {
      const c = l.static_ip_checks.find((x) => x.ip === ip)
      return { line: l.name, ip, ok: c?.outside_ok ?? null, latency: c?.latency_ms ?? null }
    })
  })
}

const internetOf = (d: LineList) => d.items.filter((l) => l.kind !== 'exchange')

/** The charts' numbers for one line over 24 hours: average and worst latency and loss. */
interface HistoryRow {
  line: string
  latency: MetricSeries | null
  loss: MetricSeries | null
}
type LinesData = LineList & { history: HistoryRow[] }

function stats(series: MetricSeries | null): { avg: number; max: number } | null {
  const v = (series?.points ?? []).map((p) => p[1]).filter((x) => Number.isFinite(x))
  return v.length ? { avg: v.reduce((a, b) => a + b, 0) / v.length, max: Math.max(...v) } : null
}

export const spec = defineSpec<LinesData>({
  page: 'lines',
  title: 'Lines',
  load: async () => {
    const lines = await api.lines()
    const history = await Promise.all(
      lines.items.map(async (l) => {
        const [latency, loss] = await Promise.all([
          api.lineMetrics(l.id, 'latency', '24h').catch(() => null),
          api.lineMetrics(l.id, 'loss', '24h').catch(() => null),
        ])
        return { line: l.name, latency, loss }
      }),
    )
    return { ...lines, history }
  },
  sections: [
    section<LineList, TradingRow>({
      key: 'trading',
      title: 'Trading lines',
      description: 'Latency, loss and market-hours uptime of each line, grouped by trading member.',
      rows: tradingRows,
      fields: [
        text<TradingRow>('group', 'Member / group', (r) => r.group, { width: 'wide' }),
        text<TradingRow>('name', 'Line', (r) => r.line.name, { width: 'wide' }),
        text<TradingRow>('role', 'Role', (r) => (r.line.pair_role ? PAIR_ROLE_LABEL[r.line.pair_role] : null), { width: 'narrow' }),
        text<TradingRow>('isp', 'Provider', (r) => r.line.isp || null),
        text<TradingRow>('segments', 'Segments', (r) => r.line.segments?.join(', ') || null, { width: 'narrow' }),
        status<TradingRow>('state', 'State', (r) => lineStatus[r.line.state]),
        text<TradingRow>('pair', 'Group state', (r) => r.pairState, { optional: true }),
        custom<TradingRow>('latency', 'Latency', (r) => ms(r.line.latency_ms), { align: 'right', width: 'narrow' }),
        custom<TradingRow>('loss', 'Loss', (r) => pct1(r.line.loss_pct), { align: 'right', width: 'narrow' }),
        custom<TradingRow>('up_today', 'Uptime today', (r) => formatPct(r.line.market_uptime_today_pct, 2), { align: 'right', width: 'narrow' }),
        custom<TradingRow>('up_30', 'Uptime 30 days', (r) => formatPct(r.line.market_uptime_30d_pct, 2), { align: 'right', width: 'narrow' }),
        text<TradingRow>('hours', 'Market hours', (r) => marketHoursLabel(r.line.market_hours), { optional: true, width: 'wide' }),
        text<TradingRow>('limit', 'Latency limit', (r) => ms(r.line.latency_threshold_ms ?? 50, 0), { optional: true }),
        text<TradingRow>(
          'checker',
          'Checked from',
          (r) => (r.line.check_method === 'server' ? CHECK_METHOD_LABEL.server : r.line.check_device_name),
          { optional: true },
        ),
        mono<TradingRow>('circuit', 'Circuit ID', (r) => r.line.circuit_id, { optional: true }),
        text<TradingRow>('support', 'Support phone', (r) => r.line.support_phone, { optional: true }),
        time<TradingRow>('changed', 'Last change', (r) => r.line.last_change_at, { optional: true }),
      ],
      empty: 'No trading lines added yet.',
    }),
    section<LineList, ProbeRow>({
      key: 'probes',
      title: 'Trading line gateway IPs',
      description: 'Each gateway IP pinged on each trading line.',
      optional: true,
      rows: probeRows,
      fields: [
        text<ProbeRow>('line', 'Line', (r) => r.line, { width: 'wide' }),
        mono<ProbeRow>('ip', 'Gateway IP', (r) => r.ip),
        custom<ProbeRow>('ok', 'Answering', (r) =>
          r.ok === null ? { status: 'unknown', text: 'No data yet' } : r.ok ? { status: 'ok', text: 'Answering' } : { status: 'crit', text: 'Not answering' },
        ),
        custom<ProbeRow>('latency', 'Avg latency', (r) => ms(r.latency), { align: 'right', width: 'narrow' }),
        custom<ProbeRow>('max', 'Max latency', (r) => ms(r.max), { align: 'right', width: 'narrow' }),
        custom<ProbeRow>('loss', 'Loss', (r) => pct1(r.loss), { align: 'right', width: 'narrow' }),
      ],
      empty: 'No gateway IPs saved.',
    }),
    section<LineList, Line>({
      key: 'internet',
      title: 'Internet lines',
      description: 'Leased lines and broadband, checked from inside and outside the office.',
      rows: internetOf,
      fields: [
        text<Line>('name', 'Line', (l) => l.name, { width: 'wide' }),
        text<Line>('kind', 'Kind', (l) => LINE_KIND_LABEL[l.kind]),
        text<Line>('isp', 'Provider', (l) => l.isp || null),
        num<Line>('speed', 'Speed (Mbps)', (l) => l.speed_mbps),
        text<Line>('branch', 'Branch', (l) => l.branch_name, { optional: true }),
        status<Line>('state', 'State', (l) => lineStatus[l.state]),
        custom<Line>('latency', 'Latency', (l) => ms(l.latency_ms, 0), { align: 'right', width: 'narrow' }),
        custom<Line>('loss', 'Loss', (l) => pct1(l.loss_pct), { align: 'right', width: 'narrow' }),
        custom<Line>('uptime', 'Uptime 30 days', (l) => formatPct(l.uptime_pct_30d, 2), { align: 'right', width: 'narrow' }),
        custom<Line>('inside', 'Inside check', (l) =>
          l.inside_ok === null ? { status: 'unknown', text: 'Not checked' } : l.inside_ok ? { status: 'ok', text: 'OK' } : { status: 'crit', text: 'Failing' },
        ),
        custom<Line>('outside', 'Outside check', (l) =>
          l.outside_ok === null ? { status: 'unknown', text: 'Not checked' } : l.outside_ok ? { status: 'ok', text: 'OK' } : { status: 'crit', text: 'Failing' },
        ),
        mono<Line>('gateway', 'Gateway', (l) => l.gateway_ip, { optional: true }),
        mono<Line>('circuit', 'Circuit ID', (l) => l.circuit_id, { optional: true }),
        text<Line>('support', 'Support phone', (l) => l.support_phone, { optional: true }),
        time<Line>('changed', 'Last change', (l) => l.last_change_at, { optional: true }),
      ],
      empty: 'No internet lines added yet.',
    }),
    section<LineList, StaticRow>({
      key: 'static',
      title: 'Internet line static IPs',
      description: 'Each static IP, tested from outside the office.',
      optional: true,
      rows: (d) => staticRows(internetOf(d)),
      fields: [
        text<StaticRow>('line', 'Line', (r) => r.line, { width: 'wide' }),
        mono<StaticRow>('ip', 'Static IP', (r) => r.ip),
        custom<StaticRow>('ok', 'Reachable', (r) =>
          r.ok === null ? { status: 'unknown', text: 'Not checked yet' } : r.ok ? { status: 'ok', text: 'Reachable' } : { status: 'crit', text: 'Unreachable' },
        ),
        custom<StaticRow>('latency', 'Latency', (r) => ms(r.latency, 0), { align: 'right', width: 'narrow' }),
      ],
      empty: 'No static IPs saved.',
    }),
    section<LinesData, HistoryRow>({
      key: 'history',
      title: 'Latency and loss (last 24 hours)',
      description: "The charts' numbers: average and worst of each line.",
      optional: true,
      rows: (d) => d.history.filter((h) => stats(h.latency) || stats(h.loss)),
      fields: [
        text<HistoryRow>('line', 'Line', (h) => h.line, { width: 'wide' }),
        custom<HistoryRow>('lat_avg', 'Average latency', (h) => ms(stats(h.latency)?.avg ?? null, 1), { align: 'right', width: 'narrow' }),
        custom<HistoryRow>('lat_max', 'Worst latency', (h) => ms(stats(h.latency)?.max ?? null, 1), { align: 'right', width: 'narrow' }),
        custom<HistoryRow>('loss_avg', 'Average loss', (h) => formatPct(stats(h.loss)?.avg ?? null, 1), { align: 'right', width: 'narrow' }),
        custom<HistoryRow>('loss_max', 'Worst loss', (h) => formatPct(stats(h.loss)?.max ?? null, 1), { align: 'right', width: 'narrow' }),
      ],
      empty: 'No history yet.',
    }),
  ],
})
