// T5: the Pending page's lists (components/pending-list.tsx): search over every visible value, filters with a chip bar
// and "Clear", a date range, and each list's open / closed state remembered per browser. Pure helpers, tested in
// list-filters.test.ts.
import { ipv4ToInt, parseCidr } from './networks'
import type { Network } from './types'

/** A filter's value for rows that have none (e.g. "No code"). */
export const NONE = '__none__'

/** A select filter: each row has zero or more values (display text); the options are what the rows have. */
export interface FilterDef<T> {
  key: string
  label: string
  values: (row: T) => (string | null | undefined)[]
  /** The option for rows without a value (e.g. "No code"); without it those rows only show while the filter is off. */
  noneLabel?: string
}

/** A date range on one timestamp of the row (inclusive local days). */
export interface DateFilterDef<T> {
  label: string
  value: (row: T) => string | null | undefined
}

/** '' = any; NONE = rows without a value. from / to: 'YYYY-MM-DD' or ''. */
export interface FilterState {
  values: Record<string, string>
  from: string
  to: string
}

export const EMPTY_FILTERS: FilterState = { values: {}, from: '', to: '' }

export interface FilterOption {
  value: string
  label: string
  count: number
}

function present(v: string | null | undefined): v is string {
  return typeof v === 'string' && v.trim() !== ''
}

/** The options of a select filter, from the rows (most rows first, then by name), with the "none" option last. */
export function filterOptions<T>(rows: T[], def: FilterDef<T>): FilterOption[] {
  const counts = new Map<string, number>()
  let none = 0
  for (const r of rows) {
    const vs = [...new Set(def.values(r).filter(present))]
    if (vs.length === 0) none++
    for (const v of vs) counts.set(v, (counts.get(v) ?? 0) + 1)
  }
  const out = [...counts.entries()]
    .map(([value, count]) => ({ value, label: value, count }))
    .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label, undefined, { numeric: true }))
  if (def.noneLabel && none > 0) out.push({ value: NONE, label: def.noneLabel, count: none })
  return out
}

/** The local day of a timestamp, 'YYYY-MM-DD' (the browser's time zone: IST in the office). */
export function localDay(ts: string | null | undefined): string | null {
  if (!ts) return null
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return null
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

export function inDateRange(ts: string | null | undefined, from: string, to: string): boolean {
  if (!from && !to) return true
  const day = localDay(ts)
  if (!day) return false
  return (!from || day >= from) && (!to || day <= to)
}

/** True when every word typed is found somewhere in the text ("lab 10.0", "pankaj accounts"). */
export function matchesWords(text: string, query: string): boolean {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return true
  const t = text.toLowerCase()
  return words.every((w) => t.includes(w))
}

export function applyFilters<T>(rows: T[], defs: FilterDef<T>[], date: DateFilterDef<T> | null, state: FilterState): T[] {
  return rows.filter((r) => {
    for (const def of defs) {
      const want = state.values[def.key]
      if (!want) continue
      const vs = def.values(r).filter(present)
      if (want === NONE ? vs.length > 0 : !vs.includes(want)) return false
    }
    return !date || inDateRange(date.value(r), state.from, state.to)
  })
}

export interface Chip {
  key: string
  label: string
}

/** "02 Oct 2026" from 'YYYY-MM-DD'. */
export function dayLabel(day: string): string {
  const [y, m, d] = day.split('-').map(Number)
  if (!y || !m || !d) return day
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
  return `${String(d).padStart(2, '0')} ${months[m - 1]} ${y}`
}

/** One chip per active filter ("Type: PC", "Requested: 01 Oct 2026 – 05 Oct 2026"); key "date" for the range. */
export function activeChips<T>(defs: FilterDef<T>[], date: DateFilterDef<T> | null, state: FilterState): Chip[] {
  const out: Chip[] = []
  for (const def of defs) {
    const v = state.values[def.key]
    if (v) out.push({ key: def.key, label: `${def.label}: ${v === NONE ? (def.noneLabel ?? 'None') : v}` })
  }
  if (date && (state.from || state.to)) {
    const range =
      state.from && state.to
        ? `${dayLabel(state.from)} – ${dayLabel(state.to)}`
        : state.from
          ? `from ${dayLabel(state.from)}`
          : `until ${dayLabel(state.to)}`
    out.push({ key: 'date', label: `${date.label}: ${range}` })
  }
  return out
}

export function withoutChip(state: FilterState, key: string): FilterState {
  if (key === 'date') return { ...state, from: '', to: '' }
  const values = { ...state.values }
  delete values[key]
  return { ...state, values }
}

export function isFiltered(state: FilterState): boolean {
  return Object.values(state.values).some(Boolean) || !!state.from || !!state.to
}

/**
 * The network a device's address is on, as shown in the Network filter: the smallest Orbit network that holds it
 * ("Trading (192.168.72.0/24)"), else its /24 ("192.168.5.0/24"). null for no or a non-IPv4 address.
 */
export function networkLabel(ip: string | null | undefined, networks: Pick<Network, 'cidr' | 'name'>[]): string | null {
  if (!ip) return null
  const n = ipv4ToInt(ip)
  if (n === null) return null
  let best: { prefix: number; label: string } | null = null
  for (const net of networks) {
    const p = parseCidr(net.cidr)
    if (!p || ((n & p.mask) >>> 0) !== p.base) continue
    if (!best || p.prefix > best.prefix) best = { prefix: p.prefix, label: net.name ? `${net.name} (${p.network})` : p.network }
  }
  if (best) return best.label
  return parseCidr(`${ip}/24`)?.network ?? null
}

/** The localStorage key of a list's open / closed state. */
export const openKey = (id: string) => `orbit-pending-${id}-open`

/** Read a list's remembered open state (default open); storage can be missing or blocked. */
export function readOpen(id: string, storage: Pick<Storage, 'getItem'> | null | undefined): boolean {
  try {
    return storage?.getItem(openKey(id)) !== '0'
  } catch {
    return true
  }
}

export function writeOpen(id: string, open: boolean, storage: Pick<Storage, 'setItem'> | null | undefined): void {
  try {
    storage?.setItem(openKey(id), open ? '1' : '0')
  } catch {
    // Private window or blocked storage: the list just opens again next time.
  }
}
