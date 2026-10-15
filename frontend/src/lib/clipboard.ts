// Reports → Copy-paste: what was copied on each PC (from the Orbit tray app) and files copied to USB drives.
// Right reports.clipboard. Dates are India (IST) days, "YYYY-MM-DD", both ends included.
import { apiGet } from './api'
import { reportQuery, type ReportFilters } from './reports'
import type { Ts } from './types'

/** 'unsupported': a session where copies can't be recorded (a Linux Wayland session), one row per session. */
export type ClipKind = 'text' | 'files' | 'image' | 'other' | 'excluded' | 'throttled' | 'usb' | 'unsupported'

export interface ClipRow {
  id: number
  at: Ts
  device_id: number
  hostname: string
  alias: string | null
  /** The person at the PC (request 103); `username` is who copied. Older backends: missing. */
  user_name?: string | null
  branch_name: string | null
  room_name: string | null
  username: string
  session_id: number | null
  kind: ClipKind
  /** Process name. "rdpclip" = it came from the branch PC through RDP; "mstsc" = it came from an RDP server. */
  app: string | null
  length: number | null
  files_count: number | null
  files_bytes: number | null
  image_w: number | null
  image_h: number | null
  drive: string | null
  has_preview: boolean
  /** 'unsupported' rows: why copies can't be recorded there ("wayland", "no_x11"). */
  reason?: string | null
}

export interface ClipDetail extends ClipRow {
  window_title: string | null
  sha256: string | null
  files: { name: string; size: number | null }[]
  format: string | null
  preview: string | null
}

export interface ClipboardReport {
  start: string
  end: string
  as_of: Ts
  summary: { copies: number; usb_files: number; pcs: number; users: number; excluded: number; throttled: number }
  by_kind: Record<ClipKind, number>
  per_day: { day: string; copies: number; usb_files: number }[]
  top_users: { username: string; copies: number; usb_files: number }[]
  top_apps: { app: string; copies: number }[]
  items: ClipRow[]
  total_rows: number
  truncated: boolean
  note: string
}

/** The report filters plus the two extra ones of this page. */
export interface ClipFilters extends ReportFilters {
  deviceId: number | null
  kind: ClipKind | ''
}

/** At most this many days per request (the server's limit, app/clipboard.py MAX_DAYS). */
export const CLIP_MAX_DAYS = 92

export const KIND_ORDER: ClipKind[] =['text', 'files', 'image', 'other', 'usb', 'excluded', 'throttled', 'unsupported']

export const KIND_LABELS: Record<ClipKind, string> = {
  text: 'Text',
  files: 'Files',
  image: 'Picture',
  other: 'Other',
  excluded: 'Hidden (password manager)',
  throttled: 'Limit reached',
  usb: 'Files to USB',
  unsupported: 'Not supported',
}

/** Why copies can't be recorded in a session ('unsupported' rows). */
export function unsupportedText(reason: string | null | undefined): string {
  if (reason === 'wayland') return "Wayland session: copies can't be recorded"
  if (reason === 'no_x11') return "No X11 libraries: copies can't be recorded"
  return "Copies can't be recorded in this session"
}

export function isClipKind(v: string | null | undefined): v is ClipKind {
  return !!v && (KIND_ORDER as string[]).includes(v)
}

function withQuery(path: string, q: Record<string, string | number>): string {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(q)) p.set(k, String(v))
  const s = p.toString()
  return s ? `${path}?${s}` : path
}

/** The query string values of the report: the common filters plus device_id and kind. */
export function clipboardQuery(f: ClipFilters): Record<string, string | number> {
  const q = reportQuery(f, { device_id: f.deviceId })
  if (f.kind) q.kind = f.kind
  return q
}

export const getClipboardReport = (f: ClipFilters) => apiGet<ClipboardReport>('/reports/clipboard', clipboardQuery(f))
export const getClipboardDetail = (id: number) => apiGet<ClipDetail>(`/reports/clipboard/${id}`)
export const clipboardExcelUrl = (f: ClipFilters) => withQuery('/api/reports/clipboard.xlsx', clipboardQuery(f))

/** "12.4 MB", "980 B": 1024-based units. */
export function bytesText(n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n) || n < 0) return '—'
  if (n < 1024) return `${Math.round(n)} B`
  const units = ['KB', 'MB', 'GB']
  let v = n
  let i = -1
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  return `${v >= 100 ? Math.round(v) : (Math.round(v * 10) / 10).toFixed(1)} ${units[i]}`
}

const num = (n: number) => n.toLocaleString('en-US')

function filesText(n: number | null): string {
  const c = n ?? 0
  return `${num(c)} ${c === 1 ? 'file' : 'files'}`
}

/** The size column: "1,234 characters", "3 files · 12.4 MB", "1920 × 1080", "5 files · 40.0 MB → E: (KINGSTON)". */
export function sizeText(
  r: Pick<ClipRow, 'kind' | 'length' | 'files_count' | 'files_bytes' | 'image_w' | 'image_h' | 'drive'> & { reason?: string | null },
): string {
  switch (r.kind) {
    case 'text':
      if (r.length === null) return '—'
      return `${num(r.length)} ${r.length === 1 ? 'character' : 'characters'}`
    case 'files':
    case 'usb': {
      let s = filesText(r.files_count)
      if (r.files_bytes !== null) s += ` · ${bytesText(r.files_bytes)}`
      if (r.kind === 'usb' && r.drive) s += ` → ${r.drive}`
      return s
    }
    case 'image':
      return r.image_w && r.image_h ? `${r.image_w} × ${r.image_h}` : '—'
    case 'excluded':
      return 'Not recorded'
    case 'throttled':
      return 'Limit reached'
    case 'unsupported':
      return unsupportedText(r.reason)
    default:
      return '—'
  }
}

/** One line on what the app name means, or null for an ordinary app. */
export function appHint(app: string | null | undefined): string | null {
  const a = (app ?? '').toLowerCase().replace(/\.exe$/, '')
  if (a === 'rdpclip') return 'Copied on the PC the user connects from, and brought into this Remote Desktop session (recorded by type only).'
  if (a === 'mstsc') return 'Copied inside a Remote Desktop session (on the server), and brought to this PC (recorded by type only).'
  return null
}

/** Bar heights (0..100) of the per-day chart, relative to the busiest day. */
export function dayBars(days: { copies: number; usb_files: number }[]): { copies: number; usb: number }[] {
  const max = Math.max(0, ...days.flatMap((d) => [d.copies, d.usb_files]))
  const h = (v: number) => (max > 0 && v > 0 ? Math.max(2, Math.round((v / max) * 100)) : 0)
  return days.map((d) => ({ copies: h(d.copies), usb: h(d.usb_files) }))
}
