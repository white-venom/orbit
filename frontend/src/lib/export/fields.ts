// Small builders for export specs: one line per column, with the app's own formatting (IST times, "—" for no value).
import { absoluteDate, absoluteTime, formatBps, formatBytesGb, formatDuration, formatNumber, formatPct } from '@/lib/format'
import type { StatusView } from '@/lib/status'
import type { ExportField, ExportSection, ExportSpec, ExportValue } from './types'

type Opts<R> = Partial<Omit<ExportField<R>, 'key' | 'label' | 'value'>>

/** Keeps a spec's data type through its sections (TypeScript infers D from load()). */
export function defineSpec<D>(spec: ExportSpec<D>): ExportSpec<D> {
  return spec
}

/** One section; infers the row type from rows(). */
export function section<D, R>(s: ExportSection<D, R>): ExportSection<D, R> {
  return s
}

export function text<R>(key: string, label: string, get: (r: R) => string | number | null | undefined, opts: Opts<R> = {}): ExportField<R> {
  return { key, label, value: (r) => get(r), ...opts }
}

/** Addresses, versions, ids. */
export function mono<R>(key: string, label: string, get: (r: R) => string | number | null | undefined, opts: Opts<R> = {}): ExportField<R> {
  return { key, label, value: (r) => get(r), mono: true, ...opts }
}

/** A count or amount, grouped the Indian way (1,23,456), right-aligned. */
export function num<R>(key: string, label: string, get: (r: R) => number | null | undefined, opts: Opts<R> = {}): ExportField<R> {
  return { key, label, value: (r) => formatNumber(get(r)), align: 'right', width: 'narrow', ...opts }
}

/** "24 Sep 2026, 10:15" in India time. */
export function time<R>(key: string, label: string, get: (r: R) => string | number | null | undefined, opts: Opts<R> = {}): ExportField<R> {
  return { key, label, value: (r) => absoluteTime(get(r)), width: 'normal', ...opts }
}

export function date<R>(key: string, label: string, get: (r: R) => string | number | null | undefined, opts: Opts<R> = {}): ExportField<R> {
  return { key, label, value: (r) => absoluteDate(get(r)), width: 'narrow', ...opts }
}

export function status<R>(key: string, label: string, get: (r: R) => StatusView | null | undefined, opts: Opts<R> = {}): ExportField<R> {
  return {
    key,
    label,
    value: (r): ExportValue => {
      const s = get(r)
      return s ? { status: s.kind, text: s.label } : null
    },
    width: 'narrow',
    ...opts,
  }
}

export function yesNo<R>(key: string, label: string, get: (r: R) => boolean | null | undefined, opts: Opts<R> = {}): ExportField<R> {
  return { key, label, value: (r) => get(r), width: 'narrow', ...opts }
}

export function duration<R>(key: string, label: string, get: (r: R) => number | null | undefined, opts: Opts<R> = {}): ExportField<R> {
  return { key, label, value: (r) => formatDuration(get(r)), align: 'right', width: 'narrow', ...opts }
}

export function pct<R>(key: string, label: string, get: (r: R) => number | null | undefined, opts: Opts<R> = {}): ExportField<R> {
  return { key, label, value: (r) => formatPct(get(r)), align: 'right', width: 'narrow', ...opts }
}

export function gb<R>(key: string, label: string, get: (r: R) => number | null | undefined, opts: Opts<R> = {}): ExportField<R> {
  return { key, label, value: (r) => formatBytesGb(get(r)), align: 'right', width: 'narrow', ...opts }
}

export function bps<R>(key: string, label: string, get: (r: R) => number | null | undefined, opts: Opts<R> = {}): ExportField<R> {
  return { key, label, value: (r) => formatBps(get(r)), align: 'right', width: 'narrow', ...opts }
}

/** Any value: a computed ExportValue (a status or text). */
export function custom<R>(key: string, label: string, value: (r: R) => ExportValue, opts: Opts<R> = {}): ExportField<R> {
  return { key, label, value, ...opts }
}

/** "Branch › Room" (or "No room yet"). */
export function where(branch: string | null | undefined, room: string | null | undefined): string | null {
  if (!branch) return room ?? null
  return room ? `${branch} › ${room}` : branch
}

/** A list as one cell: "a, b, c". */
export function list(items: (string | null | undefined)[] | null | undefined, sep = ', '): string | null {
  const xs = (items ?? []).filter((x): x is string => !!x && x.trim() !== '')
  return xs.length ? xs.join(sep) : null
}
