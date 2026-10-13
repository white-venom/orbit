// The export model: rights, the remembered choice, filters and the document (all pure, unit tested).
import type { Branch, Permission } from '@/lib/types'
import { absoluteTime, DASH } from '@/lib/format'
import type {
  DocCell,
  DocSection,
  ExportChoice,
  ExportDocument,
  ExportFilter,
  ExportFilterOption,
  ExportSection,
  ExportSpec,
  ExportValue,
  FilterValues,
  Orientation,
  PageParams,
  SectionChoice,
} from './types'

/** Rows per table in the PDF: more makes a file nobody reads and a browser tab that works for minutes. */
export const ROW_CAP = 5000
/** Rows per table in the live preview (the saved file has them all, up to ROW_CAP). */
export const PREVIEW_ROWS = 100

// ---- Rights ----

export interface Rights {
  can: (p: Permission) => boolean
  isSuperAdmin: boolean
}

export function sectionAllowed<D>(s: ExportSection<D>, rights: Rights): boolean {
  if (s.superOnly && !rights.isSuperAdmin) return false
  if (!s.perm) return true
  const perms = Array.isArray(s.perm) ? s.perm : [s.perm]
  return perms.some((p) => rights.can(p))
}

/** The sections this user may export, and (once loaded) the ones that apply to the data. */
export function availableSections<D>(spec: ExportSpec<D>, rights: Rights, data?: D): ExportSection<D>[] {
  return spec.sections.filter((s) => sectionAllowed(s, rights) && (data === undefined || !s.when || s.when(data)))
}

// ---- The choice (sections, fields, page), remembered per page in this browser ----

const STORAGE_PREFIX = 'orbit.export.v1.'

export function defaultChoice<D>(spec: ExportSpec<D>): ExportChoice {
  const sections: Record<string, SectionChoice> = {}
  for (const s of spec.sections) sections[s.key] = { on: !s.optional, fields: s.fields.filter((f) => !f.optional).map((f) => f.key) }
  // Wide tables read better across the page.
  const widest = Math.max(0, ...spec.sections.filter((s) => s.kind !== 'details').map((s) => s.fields.filter((f) => !f.optional).length))
  return { sections, orientation: widest > 6 ? 'landscape' : 'portrait' }
}

/** A saved choice laid over the defaults: sections and fields the page no longer has are dropped, new ones keep
 *  their default. Anything malformed falls back to the default. */
export function mergeChoice<D>(spec: ExportSpec<D>, saved: unknown): ExportChoice {
  const base = defaultChoice(spec)
  if (!saved || typeof saved !== 'object') return base
  const s = saved as { sections?: unknown; orientation?: unknown }
  const orientation: Orientation = s.orientation === 'landscape' || s.orientation === 'portrait' ? s.orientation : base.orientation
  const sections: Record<string, SectionChoice> = { ...base.sections }
  const savedSections = s.sections && typeof s.sections === 'object' ? (s.sections as Record<string, unknown>) : {}
  for (const sec of spec.sections) {
    const v = savedSections[sec.key] as { on?: unknown; fields?: unknown } | undefined
    if (!v || typeof v !== 'object') continue
    const known = new Set(sec.fields.map((f) => f.key))
    const fields = Array.isArray(v.fields) ? v.fields.filter((k): k is string => typeof k === 'string' && known.has(k)) : base.sections[sec.key].fields
    sections[sec.key] = { on: typeof v.on === 'boolean' ? v.on : base.sections[sec.key].on, fields }
  }
  return { sections, orientation }
}

export function loadChoice<D>(spec: ExportSpec<D>): ExportChoice {
  try {
    const raw = window.localStorage.getItem(STORAGE_PREFIX + spec.page)
    return mergeChoice(spec, raw ? JSON.parse(raw) : null)
  } catch {
    return defaultChoice(spec)
  }
}

export function saveChoice(page: string, choice: ExportChoice): void {
  try {
    window.localStorage.setItem(STORAGE_PREFIX + page, JSON.stringify(choice))
  } catch {
    // Private window or storage blocked: the choice is simply not remembered.
  }
}

export function setSectionOn(choice: ExportChoice, key: string, on: boolean): ExportChoice {
  const cur = choice.sections[key] ?? { on, fields: [] }
  return { ...choice, sections: { ...choice.sections, [key]: { ...cur, on } } }
}

export function setField(choice: ExportChoice, key: string, field: string, on: boolean): ExportChoice {
  const cur = choice.sections[key] ?? { on: true, fields: [] }
  const fields = on ? (cur.fields.includes(field) ? cur.fields : [...cur.fields, field]) : cur.fields.filter((f) => f !== field)
  return { ...choice, sections: { ...choice.sections, [key]: { ...cur, fields } } }
}

export function setAllFields<D>(choice: ExportChoice, section: ExportSection<D>, on: boolean): ExportChoice {
  const cur = choice.sections[section.key] ?? { on: true, fields: [] }
  return {
    ...choice,
    sections: { ...choice.sections, [section.key]: { ...cur, fields: on ? section.fields.map((f) => f.key) : [] } },
  }
}

/** The picked fields of a section, in the spec's order. */
export function pickedFields<D, R>(section: ExportSection<D, R>, choice: ExportChoice) {
  const picked = new Set(choice.sections[section.key]?.fields ?? [])
  return section.fields.filter((f) => picked.has(f.key))
}

/** Sections that will print: allowed, applying, ticked and with at least one field. */
export function chosenSections<D>(spec: ExportSpec<D>, choice: ExportChoice, rights: Rights, data?: D): ExportSection<D>[] {
  return availableSections(spec, rights, data).filter((s) => choice.sections[s.key]?.on && pickedFields(s, choice).length > 0)
}

// ---- Filters ----

/** The page's current filters first, then each filter's default. */
export function initialFilters(spec: Pick<ExportSpec<unknown>, 'filters'>, params: PageParams): FilterValues {
  const out: FilterValues = {}
  for (const f of spec.filters ?? []) {
    const v = params[f.key]
    out[f.key] = v === undefined || v === null || v === false ? (f.default ?? '') : String(v)
  }
  return out
}

function filterValueLabel(f: ExportFilter, value: string, tree: Branch[] | undefined, extra?: ExportFilterOption[]): string {
  if (f.type === 'select') return [...f.options, ...(extra ?? [])].find((o) => o.value === value)?.label ?? value
  if (f.type === 'branch') return tree?.find((b) => String(b.id) === value)?.name ?? `#${value}`
  if (f.type === 'room') {
    for (const b of tree ?? []) {
      const r = b.rooms.find((x) => String(x.id) === value)
      if (r) return `${b.name} › ${r.name}`
    }
    return `#${value}`
  }
  if (f.type === 'date') return dateLabel(value)
  return `“${value}”`
}

/** The filters in use, in words, for the first page ("Branch: Head office", "Search: “trd”"). */
export function filterSummary(
  spec: Pick<ExportSpec<unknown>, 'filters'>,
  filters: FilterValues,
  tree?: Branch[],
  loadedOptions?: Record<string, ExportFilterOption[]>,
): { label: string; value: string }[] {
  const out: { label: string; value: string }[] = []
  for (const f of spec.filters ?? []) {
    const v = (filters[f.key] ?? '').trim()
    if (v) out.push({ label: f.label, value: filterValueLabel(f, v, tree, loadedOptions?.[f.key]) })
  }
  return out
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** "2026-10-13" → "13 Oct 2026". */
export function dateLabel(ymd: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(ymd)
  if (!m) return ymd
  return `${m[3]} ${MONTHS[Number(m[2]) - 1] ?? m[2]} ${m[1]}`
}

/** Today in India time as yyyy-mm-dd (the date inputs and the file name). */
export function istDate(now: number = Date.now(), daysBack = 0): string {
  const d = new Date(now + 5.5 * 3600_000 - daysBack * 86_400_000)
  return d.toISOString().slice(0, 10)
}

/** The start of an IST day as an ISO time ("2026-10-13" → "2026-10-12T18:30:00.000Z"); end = the day's last second. */
export function istDayStart(ymd: string): string | undefined {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(ymd)) return undefined
  return new Date(Date.parse(`${ymd}T00:00:00+05:30`)).toISOString()
}
export function istDayEnd(ymd: string): string | undefined {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(ymd)) return undefined
  return new Date(Date.parse(`${ymd}T23:59:59.999+05:30`)).toISOString()
}

/** Case-insensitive "contains" over a few values: a text filter applied in the browser. */
export function matchesText(needle: string, ...values: (string | null | undefined)[]): boolean {
  const n = needle.trim().toLowerCase()
  if (!n) return true
  return values.some((v) => (v ?? '').toLowerCase().includes(n))
}

// ---- Cells and the document ----

export function toCell(v: ExportValue): DocCell {
  if (v === null || v === undefined) return DASH
  if (typeof v === 'object') return { t: v.text?.trim() ? v.text : DASH, s: v.status }
  if (typeof v === 'boolean') return v ? 'Yes' : 'No'
  const s = String(v).replace(/\s+/g, ' ').trim()
  return s === '' ? DASH : s
}

export function cellText(c: DocCell): string {
  return typeof c === 'string' ? c : c.t
}

export interface BuildOptions {
  title: string
  subtitle?: string | null
  note?: string
  firm?: string
  generatedBy: string
  generatedAt: number
  filters: { label: string; value: string }[]
  /** Rows per table: ROW_CAP for the file, PREVIEW_ROWS for the preview. */
  rowLimit?: number
  preview?: boolean
}

export interface BuiltDocument {
  doc: ExportDocument
  /** Rows in the file (all tables), for the audit entry and the dialog. */
  rows: number
  /** Rows the tables have before any cap. */
  totalRows: number
  sectionKeys: string[]
}

/** The document for the chosen sections and fields of the loaded data. */
export function buildDocument<D>(
  spec: ExportSpec<D>,
  data: D,
  choice: ExportChoice,
  filters: FilterValues,
  rights: Rights,
  opts: BuildOptions,
): BuiltDocument {
  const limit = opts.rowLimit ?? ROW_CAP
  const sections: DocSection[] = []
  let rows = 0
  let totalRows = 0
  let leftOut = 0
  const keys: string[] = []
  for (const s of chosenSections(spec, choice, rights, data)) {
    const fields = pickedFields(s, choice)
    const all = s.rows(data, filters)
    const note = s.note?.(data, filters) ?? null
    keys.push(s.key)
    if (s.kind === 'details') {
      const item = all[0]
      const pairs = item === undefined ? [] : fields.map((f) => ({ label: f.label, value: toCell(f.value(item)), mono: !!f.mono }))
      sections.push({ kind: 'details', title: s.title, note, pairs, empty: s.empty ?? 'Nothing reported.' })
      continue
    }
    const kept = all.slice(0, limit)
    rows += kept.length
    totalRows += all.length
    leftOut += all.length - kept.length
    sections.push({
      kind: 'table',
      title: s.title,
      note,
      columns: fields.map((f) => ({ label: f.label, align: f.align ?? 'left', mono: !!f.mono, width: f.width ?? 'normal' })),
      rows: kept.map((r) => fields.map((f) => toCell(f.value(r)))),
      total: all.length,
      empty: s.empty ?? 'Nothing to show.',
    })
  }
  const doc: ExportDocument = {
    title: opts.title.trim() || spec.title,
    subtitle: opts.subtitle ?? null,
    firm: (opts.firm ?? '').trim(),
    generatedBy: opts.generatedBy,
    generatedAt: `${absoluteTime(opts.generatedAt)} IST`,
    filters: opts.filters,
    note: (opts.note ?? '').trim(),
    orientation: choice.orientation,
    sections,
    rowsLeftOut: leftOut,
    preview: !!opts.preview,
  }
  return { doc, rows, totalRows, sectionKeys: keys }
}

/** Orbit-<page>-<yyyy-mm-dd>.pdf (the IST date). */
export function exportFileName(page: string, now: number = Date.now()): string {
  const safe = page.toLowerCase().replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '') || 'export'
  return `Orbit-${safe}-${istDate(now)}.pdf`
}

// ---- Loading many rows ----

/**
 * Loads a paged list (limit/offset APIs, at most `pageSize` per call) until it has `cap` rows or all of them.
 * Returns the rows and the server's total.
 */
export async function fetchAllPages<T>(
  fetchPage: (offset: number, limit: number) => Promise<{ items: T[]; total: number }>,
  opts: { cap?: number; pageSize?: number; signal?: AbortSignal; onProgress?: (loaded: number, total: number) => void } = {},
): Promise<{ items: T[]; total: number }> {
  const cap = opts.cap ?? ROW_CAP
  const size = opts.pageSize ?? 500
  const items: T[] = []
  let page: { items: T[]; total: number }
  do {
    if (opts.signal?.aborted) throw new DOMException('Cancelled', 'AbortError')
    page = await fetchPage(items.length, Math.min(size, cap - items.length))
    items.push(...page.items)
    opts.onProgress?.(items.length, page.total)
  } while (page.items.length > 0 && items.length < page.total && items.length < cap)
  return { items, total: Math.max(page.total, items.length) }
}

/** "Newest 5,000 of 12,340 events" when the list was cut, else null. */
export function cutNote(shown: number, total: number, what: string): string | null {
  if (total <= shown) return null
  const fmt = (n: number) => new Intl.NumberFormat('en-IN').format(n)
  return `Newest ${fmt(shown)} of ${fmt(total)} ${what}. Narrow the filters (dates, branch) to export the rest.`
}
