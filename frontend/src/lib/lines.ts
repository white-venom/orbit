// Line form (Add / Edit line on the Lines page) for trading lines and internet lines: state, checks,
// the API body, and small helpers for the trading-line cards (segments, market hours, groups).
// A trading line (API kind "exchange") is a leased circuit from the office to a trading member's or an
// exchange's network, e.g. Share India over Airtel, carrying the NSE segment.
import type { StatusView } from './status'
import type { CheckMethod, Line, LineInput, LineKind, LinePair, MarketHours, PairRole, PairState, Segment } from './types'

export const LINE_KIND_LABEL: Record<LineKind, string> = {
  exchange: 'Trading line',
  internet: 'Internet leased line',
  broadband: 'Broadband',
}

export const SEGMENTS: Segment[] = ['NSE', 'BSE', 'MCX', 'NCDEX']
/** Suggestions for the member field; any name can be typed. */
export const MEMBER_SUGGESTIONS = ['Share India', 'CNB Finwiz']

/** Default trading sessions in IST, Monday to Friday (same as the backend's market_hours.py). */
export const SEGMENT_HOURS: Record<Segment, { start: string; end: string }> = {
  NSE: { start: '09:00', end: '15:30' },
  BSE: { start: '09:00', end: '15:30' },
  MCX: { start: '09:00', end: '23:30' },
  NCDEX: { start: '09:00', end: '17:00' },
}
export const WEEKDAYS = [0, 1, 2, 3, 4]
export const DAY_SHORT = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
export const DEFAULT_LATENCY_THRESHOLD_MS = 50
export const MAX_PROBE_IPS = 8

export const PAIR_ROLE_LABEL: Record<PairRole, string> = { primary: 'Primary', backup: 'Backup' }
export const CHECK_METHOD_LABEL: Record<CheckMethod, string> = {
  agent: 'A PC on the trading network',
  server: 'The Orbit server',
}

export const pairStatus: Record<PairState, StatusView> = {
  ok: { kind: 'ok', label: 'All lines up' },
  degraded: { kind: 'warn', label: 'Degraded' },
  backup: { kind: 'warn', label: 'One line down' },
  lost: { kind: 'crit', label: 'Connectivity lost' },
  unknown: { kind: 'unknown', label: 'No data yet' },
}

/** Segments in the fixed order NSE, BSE, MCX, NCDEX. */
export function sortSegments(segs: Segment[]): Segment[] {
  return SEGMENTS.filter((s) => segs.includes(s))
}

/** Union of the segments' sessions (earliest open, latest close), Monday to Friday. */
export function defaultMarketHours(segs: Segment[]): MarketHours {
  const hours = (segs.length ? segs : (['NSE'] as Segment[])).map((s) => SEGMENT_HOURS[s])
  const start = hours.map((h) => h.start).sort()[0]
  const end = hours.map((h) => h.end).sort()[hours.length - 1]
  return { start, end, days: [...WEEKDAYS] }
}

/** "Mon–Fri 09:00–15:30 IST", or "Mon–Fri 09:00–23:30 IST (to 23:55 Nov–Mar)" when the close moves in the US winter (MCX). */
export function marketHoursLabel(mh: MarketHours | null | undefined): string {
  if (!mh) return 'Not set'
  const days = [...mh.days].sort((a, b) => a - b)
  const contiguous = days.length > 1 && days.every((d, i) => i === 0 || d === days[i - 1] + 1)
  const dayText = contiguous ? `${DAY_SHORT[days[0]]}–${DAY_SHORT[days[days.length - 1]]}` : days.map((d) => DAY_SHORT[d]).join(', ')
  const winter = mh.winter_end && mh.winter_end !== mh.end ? ` (to ${mh.winter_end} Nov–Mar)` : ''
  return `${dayText} ${mh.start}–${mh.end} IST${winter}`
}

export interface LineForm {
  name: string
  kind: LineKind
  isp: string
  speed: string
  branchId: string
  circuitId: string
  gateway: string
  staticIps: string
  supportPhone: string
  firewallId: string
  firewallPort: string
  // Trading lines
  member: string
  segments: Segment[]
  probeIps: string
  latencyThreshold: string
  marketStart: string
  marketEnd: string
  marketDays: number[]
  pairRole: '' | PairRole
  pairGroup: string
  checkMethod: CheckMethod
  checkDeviceId: string
}

export function initialLineForm(l: Line | null, kind: LineKind = 'internet'): LineForm {
  const segments = sortSegments(l?.segments ?? [])
  const mh = l?.market_hours ?? defaultMarketHours(segments)
  // The group only shows when it differs from the member (the default).
  const group = l?.pair_group && l.pair_group !== (l.member ?? '') ? l.pair_group : ''
  return {
    name: l?.name ?? '',
    kind: l?.kind ?? kind,
    isp: l?.isp ?? '',
    speed: l?.speed_mbps != null ? String(l.speed_mbps) : '',
    branchId: l?.branch_id != null ? String(l.branch_id) : '',
    circuitId: l?.circuit_id ?? '',
    gateway: l?.gateway_ip ?? '',
    staticIps: (l?.static_ips ?? []).join('\n'),
    supportPhone: l?.support_phone ?? '',
    firewallId: l?.firewall_id != null ? String(l.firewall_id) : '',
    firewallPort: l?.firewall_port ?? '',
    member: l?.member ?? '',
    segments,
    probeIps: (l?.probe_ips ?? []).join('\n'),
    latencyThreshold: String(l?.latency_threshold_ms ?? DEFAULT_LATENCY_THRESHOLD_MS),
    marketStart: mh.start,
    marketEnd: mh.end,
    marketDays: [...mh.days],
    pairRole: l?.pair_role ?? '',
    pairGroup: group === segments.join('+') ? '' : group,
    checkMethod: l?.check_method ?? 'agent',
    checkDeviceId: l?.check_device_id != null ? String(l.check_device_id) : '',
  }
}

/** Ticking a segment on or off moves the market hours to the new default, unless they were edited. */
export function withSegments(f: LineForm, segments: Segment[]): LineForm {
  const cur = defaultMarketHours(f.segments)
  const untouched = f.marketStart === cur.start && f.marketEnd === cur.end && f.marketDays.join() === WEEKDAYS.join()
  const next = { ...f, segments: sortSegments(segments) }
  if (untouched) {
    const d = defaultMarketHours(next.segments)
    Object.assign(next, { marketStart: d.start, marketEnd: d.end })
  }
  return next
}

const IPV4 = /^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$/
// Loose IPv6 check; the server does the exact one.
const IPV6 = /^[0-9a-f:]+$/i
const HHMM = /^([01]\d|2[0-3]):[0-5]\d$/

export function isIp(s: string): boolean {
  return IPV4.test(s) || (s.includes(':') && IPV6.test(s))
}

export function isIpv4(s: string): boolean {
  return IPV4.test(s)
}

/** "1.2.3.4, 1.2.3.5" or one per line → ["1.2.3.4", "1.2.3.5"] (blank entries dropped). */
export function splitIps(text: string): string[] {
  return text
    .split(/[\s,;]+/)
    .map((s) => s.trim())
    .filter(Boolean)
}

export type LineFormErrors = Partial<
  Record<
    | 'name'
    | 'speed'
    | 'branchId'
    | 'gateway'
    | 'staticIps'
    | 'segments'
    | 'probeIps'
    | 'latencyThreshold'
    | 'marketHours'
    | 'checkDeviceId',
    string
  >
>

export function validateLineForm(f: LineForm, opts: { branchRequired: boolean }): LineFormErrors {
  const e: LineFormErrors = {}
  if (!f.name.trim()) e.name = 'Name is required'
  else if (f.name.trim().length > 120) e.name = 'Up to 120 characters'
  if (f.speed.trim() && !/^\d{1,6}$/.test(f.speed.trim())) e.speed = 'Whole number of Mbps, e.g. 100'
  if (opts.branchRequired && !f.branchId) e.branchId = 'Choose a branch'
  if (f.kind === 'exchange') {
    if (f.segments.length === 0) e.segments = 'Tick at least one segment the line carries'
    const ips = [...new Set(splitIps(f.probeIps))]
    const bad = ips.filter((ip) => !isIpv4(ip))
    if (ips.length === 0) e.probeIps = 'Enter at least one gateway IP to ping'
    else if (bad.length) e.probeIps = `Not an IPv4 address: ${bad.slice(0, 3).join(', ')}${bad.length > 3 ? '…' : ''}`
    else if (ips.length > MAX_PROBE_IPS) e.probeIps = `Up to ${MAX_PROBE_IPS} IPs per line`
    const t = f.latencyThreshold.trim()
    if (!/^\d{1,5}$/.test(t) || Number(t) < 1 || Number(t) > 10000) e.latencyThreshold = 'Whole number of ms, 1 to 10000, e.g. 50'
    if (!HHMM.test(f.marketStart) || !HHMM.test(f.marketEnd)) e.marketHours = 'Use 24-hour times, e.g. 09:00 and 15:30'
    else if (f.marketEnd <= f.marketStart) e.marketHours = 'The market must close after it opens (same day)'
    else if (f.marketDays.length === 0) e.marketHours = 'Choose at least one trading day'
    if (f.checkMethod === 'agent' && !f.checkDeviceId) e.checkDeviceId = 'Choose the PC that pings this line'
  } else {
    if (f.gateway.trim() && !isIp(f.gateway.trim())) e.gateway = 'Enter an IP address, e.g. 203.0.113.1'
    const bad = splitIps(f.staticIps).filter((ip) => !isIp(ip))
    if (bad.length) e.staticIps = `Not an IP address: ${bad.slice(0, 3).join(', ')}${bad.length > 3 ? '…' : ''}`
  }
  return e
}

export function lineBody(f: LineForm): LineInput {
  const text = (s: string) => s.trim() || null
  const base: LineInput = {
    name: f.name.trim(),
    kind: f.kind,
    isp: f.isp.trim(),
    speed_mbps: f.speed.trim() ? Number(f.speed.trim()) : null,
    branch_id: f.branchId ? Number(f.branchId) : null,
    circuit_id: text(f.circuitId),
    gateway_ip: text(f.gateway),
    static_ips: splitIps(f.staticIps),
    support_phone: text(f.supportPhone),
    firewall_id: f.firewallId ? Number(f.firewallId) : null,
    firewall_port: f.firewallId ? text(f.firewallPort) : null,
  }
  if (f.kind !== 'exchange') return base
  return {
    ...base,
    // Trading lines have no gateway or static IPs of their own: the probe IPs are what is checked.
    gateway_ip: null,
    static_ips: [],
    member: text(f.member),
    segments: sortSegments(f.segments),
    probe_ips: [...new Set(splitIps(f.probeIps))],
    latency_threshold_ms: Number(f.latencyThreshold.trim()),
    market_hours: { start: f.marketStart, end: f.marketEnd, days: [...f.marketDays].sort((a, b) => a - b) },
    pair_role: f.pairRole || null,
    pair_group: text(f.pairGroup),
    check_method: f.checkMethod,
    check_device_id: f.checkMethod === 'agent' && f.checkDeviceId ? Number(f.checkDeviceId) : null,
  }
}

/** Trading lines grouped as the API's groups say, in the API's order; lines without a group go last. */
export function exchangeGroups(lines: Line[], pairs: LinePair[] | undefined): { pair: LinePair | null; lines: Line[] }[] {
  const exchange = lines.filter((l) => l.kind === 'exchange')
  const byId = new Map(exchange.map((l) => [l.id, l]))
  const used = new Set<number>()
  const out: { pair: LinePair | null; lines: Line[] }[] = []
  for (const p of pairs ?? []) {
    const members = p.line_ids.map((id) => byId.get(id)).filter((l): l is Line => !!l)
    if (members.length === 0) continue
    members.forEach((l) => used.add(l.id))
    out.push({ pair: p, lines: members })
  }
  const rest = exchange.filter((l) => !used.has(l.id))
  if (rest.length) out.push({ pair: null, lines: rest })
  return out
}
