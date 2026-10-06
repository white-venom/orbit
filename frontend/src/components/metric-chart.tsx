import { useMemo } from 'react'
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from 'recharts'
import type { MetricSeries } from '@/lib/types'
import { absoluteTime, clockTime, formatBps, shortDate, DASH } from '@/lib/format'
import { mergeSeries, niceTimeTicks } from '@/lib/chart'
import { Skeleton } from '@/components/ui/feedback'

export interface SeriesSpec {
  key: string
  label: string
  data: MetricSeries | undefined
  /** 1-based slot in the fixed chart palette (MASTER.md §3 Charts). */
  slot: 1 | 2 | 3 | 4 | 5
}

function formatValue(unit: string, v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return DASH
  if (unit === 'bps') return formatBps(v)
  if (unit === '%') return `${v.toFixed(v < 10 ? 1 : 0)}%`
  if (unit === 'ms') return `${v.toFixed(v < 10 ? 1 : 0)} ms`
  return `${v.toFixed(1)} ${unit}`
}

/**
 * Small time-series chart: 2px lines, one y-axis, recessive grid, crosshair tooltip,
 * legend only when there are 2+ series (dataviz rules).
 */
export function MetricChart({ series, height = 180, range }: { series: SeriesSpec[]; height?: number; range: string }) {
  const unit = series.find((s) => s.data)?.data?.unit ?? ''
  const loading = series.some((s) => !s.data)

  // Points of different series are a few seconds apart: mergeSeries lines them up (and keeps real gaps).
  const rows = useMemo(() => mergeSeries(series.map((s) => ({ key: s.key, points: s.data?.points ?? [] }))), [series])
  // Round times on the time axis (10:00, 12:00 … or midnights), not evenly split from the first point (10:16, 12:25 …).
  const ticks = useMemo(() => (rows.length ? niceTimeTicks(rows[0].t, rows[rows.length - 1].t) : []), [rows])

  if (loading) return <Skeleton className="w-full" />
  if (rows.length === 0)
    return (
      <div className="flex items-center justify-center text-sm text-subtle" style={{ height }}>
        No data yet
      </div>
    )

  const tickFmt = (t: number) => {
    if (range === '7d') return shortDate(t)
    return clockTime(t)
  }

  return (
    <div>
      {series.length > 1 ? (
        <div className="mb-2 flex flex-wrap gap-x-4 gap-y-1" aria-hidden>
          {series.map((s) => (
            <span key={s.key} className="inline-flex items-center gap-1.5 text-xs text-muted">
              <span className="h-0.5 w-3 rounded-full" style={{ background: `var(--chart-${s.slot})` }} />
              {s.label}
            </span>
          ))}
        </div>
      ) : null}
      <div style={{ height }} role="img" aria-label={`${series.map((s) => s.label).join(' and ')} over ${range}`}>
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={rows} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
            <CartesianGrid stroke="var(--border)" vertical={false} />
            <XAxis
              dataKey="t"
              type="number"
              scale="time"
              domain={['dataMin', 'dataMax']}
              ticks={ticks.length >= 2 ? ticks : undefined}
              tickFormatter={tickFmt}
              tick={{ fill: 'var(--text-subtle)', fontSize: 12 }}
              tickLine={false}
              axisLine={{ stroke: 'var(--border)' }}
              minTickGap={40}
            />
            <YAxis
              // "60.0 Mbps" needs more room than "100%"; 64px cut the first digit off.
              width={unit === 'bps' ? 80 : 64}
              tickFormatter={(v: number) => formatValue(unit, v)}
              tick={{ fill: 'var(--text-subtle)', fontSize: 12 }}
              tickLine={false}
              axisLine={false}
              domain={unit === '%' ? [0, 100] : [0, 'auto']}
            />
            <RTooltip
              cursor={{ stroke: 'var(--border-strong)', strokeWidth: 1 }}
              content={({ active, payload, label }) => {
                if (!active || !payload?.length) return null
                return (
                  <div className="rounded-md border border-border bg-surface px-2.5 py-1.5 text-xs shadow-pop">
                    <div className="mb-1 text-subtle">{absoluteTime(Number(label))}</div>
                    {payload.map((p) => {
                      const spec = series.find((s) => s.key === p.dataKey)
                      return (
                        <div key={String(p.dataKey)} className="flex items-center gap-2">
                          <span className="h-0.5 w-3 rounded-full" style={{ background: `var(--chart-${spec?.slot ?? 1})` }} />
                          <span className="text-muted">{spec?.label}</span>
                          <span className="ml-auto pl-3 font-medium text-text">{formatValue(unit, p.value as number)}</span>
                        </div>
                      )
                    })}
                  </div>
                )
              }}
            />
            {series.map((s) => (
              <Line
                key={s.key}
                dataKey={s.key}
                type="monotone"
                stroke={`var(--chart-${s.slot})`}
                strokeWidth={2}
                dot={false}
                activeDot={{ r: 4, strokeWidth: 2, stroke: 'var(--surface)' }}
                isAnimationActive={false}
                connectNulls={false}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

export function RangePicker({ value, onChange }: { value: '1h' | '24h' | '7d'; onChange: (v: '1h' | '24h' | '7d') => void }) {
  return (
    <div role="radiogroup" aria-label="Time range" className="inline-flex rounded-md border border-border-strong p-0.5">
      {(['1h', '24h', '7d'] as const).map((r) => (
        <button
          key={r}
          role="radio"
          aria-checked={value === r}
          onClick={() => onChange(r)}
          className={
            value === r
              ? 'h-6 rounded-sm bg-surface-3 px-2 text-xs font-medium text-text'
              : 'h-6 rounded-sm px-2 text-xs text-muted hover:text-text'
          }
        >
          {r}
        </button>
      ))}
    </div>
  )
}
