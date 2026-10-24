// The Ping tab on a device page (backend: app/ping.py). The form rules, the plain-language status lines and the
// small bits of maths live here so they can be tested without the page.

export type PingSource = 'server' | 'pc'
export type PingKind = 'ping' | 'port' | 'trace'
export type PingStatus = 'ok' | 'timeout' | 'error' | 'open' | 'closed'

export interface PingReply {
  seq: number
  target: string
  at: number
  ms: number | null
  ttl: number | null
  status: PingStatus
  detail: string | null
}

export interface PingSummary {
  sent: number
  received: number
  loss_pct: number
  min_ms: number | null
  avg_ms: number | null
  max_ms: number | null
  jitter_ms: number | null
  last_error: string | null
}

export const TRACE_NOTE =
  "Trace route runs from the PC: the Orbit server sits behind its virtual machine's network, so a trace from it can't show the office route."

export interface PingHop {
  note?: string | null
  hop: number
  address: string | null
  avg_ms: number | null
  loss_pct: number
}

export interface PingJob {
  id: string
  state: 'running' | 'done' | 'stopped' | 'error'
  kind: PingKind
  source: PingSource
  targets: string[]
  port: number | null
  count: number | null
  elapsed: number
  error: string | null
  summary: Record<string, PingSummary>
  replies: PingReply[]
  next_seq: number
  hops: PingHop[]
}

export const PORT_PRESETS: { port: number; label: string }[] = [
  { port: 3389, label: '3389 Remote Desktop (RDP)' },
  { port: 445, label: '445 File sharing' },
  { port: 5985, label: '5985 WinRM' },
  { port: 22, label: '22 SSH' },
  { port: 80, label: '80 Web (http)' },
  { port: 443, label: '443 Web (https)' },
  { port: 8443, label: '8443 Orbit' },
  { port: 10050, label: '10050 Monitoring agent' },
  { port: 10051, label: '10051 Monitoring server' },
]

export const LIMITS = {
  count: [1, 500],
  interval: [0.2, 10],
  timeout: [0.5, 10],
  size: [32, 1472],
  targets: 10,
} as const

export interface PingForm {
  source: PingSource
  kind: PingKind
  ips: string[] // the PC's own addresses that are ticked
  extra: string
  port: string // a preset number or a typed one
  count: string
  nonStop: boolean
  interval: string
  timeout: string
  size: string
}

export const DEFAULT_FORM: PingForm = {
  source: 'server',
  kind: 'ping',
  ips: [],
  extra: '',
  port: '3389',
  count: '4',
  nonStop: false,
  interval: '1',
  timeout: '2',
  size: '32',
}

export function typedAddresses(text: string): string[] {
  return text.split(/[\s,;]+/).filter(Boolean)
}

function inRange(text: string, lo: number, hi: number): number | null {
  if (text.trim() === '') return null
  const n = Number(text)
  return Number.isFinite(n) && n >= lo && n <= hi ? n : null
}

/** Why the form can't be started yet, in plain words; null when it is fine. */
export function formError(f: PingForm): string | null {
  const total = new Set([...f.ips, ...typedAddresses(f.extra)]).size
  if (total === 0) return 'Pick at least one address, or type one.'
  if (total > LIMITS.targets) return `At most ${LIMITS.targets} addresses at a time.`
  if (f.kind === 'trace' && total !== 1) return 'Trace route takes one address.'
  if (f.kind === 'trace' && f.source !== 'pc') return TRACE_NOTE
  if (f.kind === 'port' && inRange(f.port, 1, 65535) === null) return 'Port must be a number from 1 to 65535.'
  if (f.kind !== 'trace') {
    if (!f.nonStop && inRange(f.count, ...LIMITS.count) === null)
      return `How many: a whole number from ${LIMITS.count[0]} to ${LIMITS.count[1]}, or Non-stop.`
    if (inRange(f.interval, ...LIMITS.interval) === null)
      return `Wait between tries: ${LIMITS.interval[0]} to ${LIMITS.interval[1]} seconds.`
  }
  if (inRange(f.timeout, ...LIMITS.timeout) === null) return `Wait for an answer: ${LIMITS.timeout[0]} to ${LIMITS.timeout[1]} seconds.`
  if (f.kind === 'ping' && inRange(f.size, ...LIMITS.size) === null) return `Packet size: ${LIMITS.size[0]} to ${LIMITS.size[1]} bytes.`
  return null
}

/** The POST body for the form (call formError first). */
export function buildRequest(f: PingForm) {
  return {
    source: f.source,
    kind: f.kind,
    device_ips: f.ips,
    extra: f.extra.trim() || null,
    port: f.kind === 'port' ? Number(f.port) : null,
    count: f.nonStop ? null : Math.round(Number(f.count) || 4),
    interval: Number(f.interval) || 1,
    timeout: Number(f.timeout) || 2,
    size: Number(f.size) || 32,
  }
}

/** One plain line for a reply. */
export function statusLabel(r: Pick<PingReply, 'status' | 'detail'>, kind: PingKind): string {
  switch (r.status) {
    case 'ok':
      return 'Answering'
    case 'open':
      return 'Port open'
    case 'closed':
      return 'Port closed'
    case 'timeout':
      return kind === 'port' ? 'Timed out (blocked or no answer)' : 'No answer'
    default:
      return r.detail || 'Failed'
  }
}

export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '–'
  // A PC reports whole milliseconds, so a fast reply on the office LAN is 0: show it as under 1 ms.
  if (ms < 0.5) return '<1'
  return ms < 10 ? ms.toFixed(1) : String(Math.round(ms))
}

/** The verdict above the tiles, for people who don't read the numbers. */
export function verdict(s: PingSummary, kind: PingKind): { tone: 'ok' | 'warn' | 'crit' | 'idle'; text: string } {
  if (s.sent === 0) return { tone: 'idle', text: 'Waiting for the first answer…' }
  if (s.received === 0) {
    return {
      tone: 'crit',
      text: kind === 'port' ? 'Port not reachable. It is closed, blocked, or the PC is off.' : 'No answer. The PC may be off, or it blocks ping.',
    }
  }
  if (s.loss_pct > 0) return { tone: 'warn', text: `${s.loss_pct}% of the tries got no answer.` }
  return { tone: 'ok', text: kind === 'port' ? 'Port open. All tries connected.' : 'All tries answered.' }
}

/** Points for a small line chart: x from 0..width, y from 0..height (a failed try breaks the line). */
export function sparkPoints(values: (number | null)[], width: number, height: number): { path: string; gaps: number[] } {
  const ok = values.filter((v): v is number => v !== null)
  if (ok.length === 0) return { path: '', gaps: [] }
  const max = Math.max(...ok, 1)
  const step = values.length > 1 ? width / (values.length - 1) : 0
  let path = ''
  let pen = false
  const gaps: number[] = []
  values.forEach((v, i) => {
    const x = (i * step).toFixed(1)
    if (v === null) {
      pen = false
      gaps.push(Number(x))
      return
    }
    const y = (height - (v / max) * (height - 2) - 1).toFixed(1)
    path += `${pen ? 'L' : 'M'}${x} ${y} `
    pen = true
  })
  return { path: path.trim(), gaps }
}

function csvCell(v: string | number | null): string {
  const s = v === null ? '' : String(v)
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}

export function toCsv(replies: PingReply[], kind: PingKind): string {
  const head = ['seq', 'seconds', 'address', 'ms', 'ttl', 'result']
  const rows = replies.map((r) => [r.seq, r.at, r.target, r.ms, r.ttl, statusLabel(r, kind)].map(csvCell).join(','))
  return [head.join(','), ...rows].join('\r\n') + '\r\n'
}

/** Plain text for "Copy": the replies, oldest first, one per line. */
export function toText(replies: PingReply[], kind: PingKind): string {
  return replies
    .map((r) => `#${r.seq}  ${r.target}  ${r.ms === null ? '-' : formatMs(r.ms) + ' ms'}${r.ttl ? '  TTL ' + r.ttl : ''}  ${statusLabel(r, kind)}`)
    .join('\n')
}
