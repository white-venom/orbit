// Rows for the small time-series charts (MetricChart): several series merged on one time axis.

export type ChartRow = { t: number } & Record<string, number | null>

export interface ChartSeriesInput {
  key: string
  points: [string, number][]
}

/** Typical gap between two points of a series (median), in ms; null with fewer than 2 points. */
export function seriesStep(points: [string, number][]): number | null {
  const ts = points.map(([t]) => Date.parse(t)).filter((t) => !Number.isNaN(t)).sort((a, b) => a - b)
  const gaps: number[] = []
  for (let i = 1; i < ts.length; i++) if (ts[i] > ts[i - 1]) gaps.push(ts[i] - ts[i - 1])
  if (gaps.length === 0) return null
  gaps.sort((a, b) => a - b)
  return gaps[Math.floor(gaps.length / 2)]
}

/**
 * One row per time step with every series' value. Zabbix collects each item at its own offset (download at :37,
 * upload at :39), so points of the other series join the nearest row of the first series within half a step
 * instead of needing the exact same timestamp; otherwise every row would hold one value and the lines, which
 * don't bridge missing values, would draw nothing. Where the data has a real gap (more than 2.5 steps with no
 * point), an empty row is added so the line breaks there instead of drawing across the gap.
 */
export function mergeSeries(series: ChartSeriesInput[]): ChartRow[] {
  const withData = series.filter((s) => s.points.length > 0)
  if (withData.length === 0) return []
  const steps = withData.map((s) => seriesStep(s.points)).filter((s): s is number => s !== null)
  const step = steps.length > 0 ? Math.max(...steps) : 60_000
  const keys = series.map((s) => s.key)
  const empty = (t: number): ChartRow => {
    const row = { t } as ChartRow
    for (const k of keys) row[k] = null
    return row
  }

  // The series with the most points sets the rows; the others snap to them.
  const [base, ...rest] = [...withData].sort((a, b) => b.points.length - a.points.length)
  const rows: ChartRow[] = []
  for (const [ts, v] of base.points) {
    const t = Date.parse(ts)
    if (Number.isNaN(t)) continue
    const row = empty(t)
    row[base.key] = v
    rows.push(row)
  }
  rows.sort((a, b) => a.t - b.t)

  const nearest = (t: number): ChartRow | undefined => {
    let lo = 0
    let hi = rows.length - 1
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (rows[mid].t < t) lo = mid + 1
      else hi = mid
    }
    const cands = [rows[lo - 1], rows[lo]].filter(Boolean)
    return cands.sort((a, b) => Math.abs(a.t - t) - Math.abs(b.t - t))[0]
  }

  for (const s of rest) {
    const extra: ChartRow[] = []
    for (const [ts, v] of s.points) {
      const t = Date.parse(ts)
      if (Number.isNaN(t)) continue
      const near = nearest(t)
      if (near && Math.abs(near.t - t) <= step / 2 && near[s.key] === null) {
        near[s.key] = v
      } else {
        const row = empty(t)
        row[s.key] = v
        extra.push(row)
      }
    }
    rows.push(...extra)
    rows.sort((a, b) => a.t - b.t)
  }

  // Break the lines where no series had data for a while.
  const out: ChartRow[] = []
  for (const row of rows) {
    const prev = out[out.length - 1]
    if (prev && row.t - prev.t > step * 2.5) out.push(empty(prev.t + step))
    out.push(row)
  }
  return out
}

const MIN = 60_000
const HOUR = 60 * MIN
const DAY = 24 * HOUR
const TICK_STEPS = [5 * MIN, 10 * MIN, 15 * MIN, 30 * MIN, HOUR, 2 * HOUR, 3 * HOUR, 4 * HOUR, 6 * HOUR, 12 * HOUR, DAY, 2 * DAY]

/**
 * Round time-axis ticks between `min` and `max` (epoch ms): 10:00, 12:00, 14:00 … or midnights for days, never odd
 * times like 10:16 / 12:25. Rounded in the browser's own time zone (India is UTC+05:30, so hours must not be rounded
 * in UTC). At most `maxTicks` ticks, the smallest step that fits.
 */
export function niceTimeTicks(min: number, max: number, maxTicks = 6): number[] {
  if (!Number.isFinite(min) || !Number.isFinite(max) || max <= min) return []
  const offset = -new Date(min).getTimezoneOffset() * MIN
  const step = TICK_STEPS.find((s) => Math.floor((max - min) / s) + 1 <= maxTicks) ?? TICK_STEPS[TICK_STEPS.length - 1]
  const ticks: number[] = []
  for (let t = Math.ceil((min + offset) / step) * step - offset; t <= max; t += step) ticks.push(t)
  return ticks
}
