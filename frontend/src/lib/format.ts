// Formatting helpers. Unknown values render as an em dash, never as 0.

export const DASH = '—'

const TZ = 'Asia/Kolkata'

export function formatBps(bps: number | null | undefined): string {
  if (bps === null || bps === undefined) return DASH
  const units = ['bps', 'Kbps', 'Mbps', 'Gbps']
  let v = bps
  let i = 0
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000
    i++
  }
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`
}

export function formatBytesGb(gb: number | null | undefined): string {
  if (gb === null || gb === undefined) return DASH
  if (gb >= 1000) return `${(gb / 1000).toFixed(1)} TB`
  return `${gb >= 100 ? Math.round(gb) : gb.toFixed(1)} GB`
}

export function formatPct(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined) return DASH
  return `${v.toFixed(digits)}%`
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return DASH
  const s = Math.max(0, Math.floor(seconds))
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  if (d > 0) return `${d}d ${h}h`
  if (h > 0) return `${h}h ${m}m`
  if (m > 0) return `${m}m`
  return `${s}s`
}

export function relativeTime(ts: string | null | undefined, now: number = Date.now()): string {
  if (!ts) return DASH
  const t = Date.parse(ts)
  if (Number.isNaN(t)) return DASH
  const diff = Math.round((now - t) / 1000)
  if (diff < 0) return 'just now'
  if (diff < 10) return 'just now'
  if (diff < 60) return `${diff}s ago`
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`
  return `${Math.floor(diff / 86400)}d ago`
}

const dtf = new Intl.DateTimeFormat('en-IN', {
  timeZone: TZ,
  day: '2-digit',
  month: 'short',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

export function absoluteTime(ts: string | null | undefined): string {
  if (!ts) return DASH
  const t = Date.parse(ts)
  if (Number.isNaN(t)) return DASH
  return dtf.format(t)
}

const tf = new Intl.DateTimeFormat('en-IN', { timeZone: TZ, hour: '2-digit', minute: '2-digit', hour12: false })
export function clockTime(ts: string | number): string {
  return tf.format(typeof ts === 'number' ? ts : Date.parse(ts))
}

export function formatNumber(n: number | null | undefined): string {
  if (n === null || n === undefined) return DASH
  return new Intl.NumberFormat('en-IN').format(n)
}
