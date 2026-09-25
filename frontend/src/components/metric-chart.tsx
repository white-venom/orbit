import { useMemo } from 'react'
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from 'recharts'
import type { MetricSeries } from '@/lib/types'
import { clockTime, formatBps, DASH } from '@/lib/format'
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

  const rows = useMemo(() => {
    const map = new Map<number, Record<string, number>>()
    for (const s of series) {
      for (const [ts, v] of s.data?.points ?? []) {
        const t = Date.parse(ts)
        const row = map.get(t) ?? { t }
        row[s.key] = v
        map.set(t, row)
      }
    }
    return [...map.values()].sort((a, b) => a.t - b.t)
  }, [series])

  if (loading) return <Skeleton className="w-full" />
  if (rows.length === 0)
    return (
      <div className="flex items-center justify-center text-sm text-subtle" style={{ height }}>
        No data yet
      </div>
    )

  const tickFmt = (t: number) => {
    if (range === '7d') return new Date(t).toLocaleDateString('en-IN', { day: '2-digit', month: 'short', timeZone: 'Asia/Kolkata' })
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
                    <div className="mb-1 text-subtle">{new Date(Number(label)).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', hour12: false })}</div>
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
