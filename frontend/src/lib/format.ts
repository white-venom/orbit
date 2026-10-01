// Formatting helpers. Unknown values render as an em dash, never as 0.

export const DASH = '—'

/** The text, trimmed, or null when there is none: an agent sends "" for a value it could not read. */
export function presentText(v: string | null | undefined): string | null {
  const s = (v ?? '').trim()
  return s === '' ? null : s
}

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

// Fixed month names: the "en-IN" locale data says "Sept" in some browsers; the design spec is "24 Sep 2026, 10:15".
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const IST_OFFSET_MS = 5.5 * 3600_000 // India has no daylight saving time
const pad2 = (n: number) => String(n).padStart(2, '0')

/** Calendar parts of a moment in India time. */
function istParts(t: number) {
  const d = new Date(t + IST_OFFSET_MS)
  return { y: d.getUTCFullYear(), m: d.getUTCMonth(), d: d.getUTCDate(), h: d.getUTCHours(), min: d.getUTCMinutes() }
}

function toMs(ts: string | number | null | undefined): number | null {
  if (ts === null || ts === undefined || ts === '') return null
  const t = typeof ts === 'number' ? ts : Date.parse(ts)
  return Number.isNaN(t) ? null : t
}

/** "24 Sep 2026, 10:15" (24h, India time). */
export function absoluteTime(ts: string | number | null | undefined): string {
  const t = toMs(ts)
  if (t === null) return DASH
  const p = istParts(t)
  return `${pad2(p.d)} ${MONTHS[p.m]} ${p.y}, ${pad2(p.h)}:${pad2(p.min)}`
}

/** "24 Sep 2026" (India time). */
export function absoluteDate(ts: string | number | null | undefined): string {
  const t = toMs(ts)
  if (t === null) return DASH
  const p = istParts(t)
  return `${pad2(p.d)} ${MONTHS[p.m]} ${p.y}`
}

/** "24 Sep" for chart axes. */
export function shortDate(ts: string | number): string {
  const t = toMs(ts)
  if (t === null) return DASH
  const p = istParts(t)
  return `${pad2(p.d)} ${MONTHS[p.m]}`
}

/** "today" / "yesterday" / "3 days ago" by calendar day in India time (same wording as the backend's issue text). */
export function daysAgo(ts: string | null | undefined, now: number = Date.now()): string {
  const t = toMs(ts)
  if (t === null) return DASH
  const day = (ms: number) => Math.floor((ms + IST_OFFSET_MS) / 86_400_000)
  const days = day(now) - day(t)
  if (days <= 0) return 'today'
  if (days === 1) return 'yesterday'
  return `${days} days ago`
}

const tf = new Intl.DateTimeFormat('en-IN', { timeZone: TZ, hour: '2-digit', minute: '2-digit', hour12: false })
export function clockTime(ts: string | number): string {
  return tf.format(typeof ts === 'number' ? ts : Date.parse(ts))
}

// "2026-02-16 06:13:44.000+05:30", "2026-02-16T06:13:44Z", "2026-02-16": some installers write a date as the version.
const DATE_VERSION_RE = /^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?\s*(Z|[+-]\d{2}:?\d{2})?$/

/** A software version for display: a date-time "version" (Mesh Agent) shows as a date. */
export function softwareVersion(v: string | null | undefined): { text: string; isDate: boolean } {
  const s = (v ?? '').trim()
  if (!s) return { text: DASH, isDate: false }
  if (DATE_VERSION_RE.test(s)) {
    const iso = s.replace(' ', 'T').replace(/([+-]\d{2})(\d{2})$/, '$1:$2')
    const t = Date.parse(/^\d{4}-\d{2}-\d{2}$/.test(s) ? `${s}T00:00:00+05:30` : iso)
    if (!Number.isNaN(t)) return { text: absoluteDate(t), isDate: true }
  }
  return { text: s, isDate: false }
}

export function formatNumber(n: number | null | undefined): string {
  if (n === null || n === undefined) return DASH
  return new Intl.NumberFormat('en-IN').format(n)
}

/**
 * Sort value for an IPv4 address or network ("192.168.5.9", "192.168.5.0/24"): each part padded, so tables order
 * addresses by number (…5.9 before …5.10, …5.x before …72.x). Anything else sorts as its own text; no address last.
 */
export function ipSortKey(ip: string | null | undefined): string | null {
  if (!ip) return null
  const [addr, prefix] = ip.trim().split('/')
  const parts = addr.split('.')
  if (parts.length !== 4 || parts.some((p) => !/^\d{1,3}$/.test(p))) return ip
  const key = parts.map((p) => p.padStart(3, '0')).join('.')
  return prefix !== undefined ? `${key}/${prefix.padStart(2, '0')}` : key
}
