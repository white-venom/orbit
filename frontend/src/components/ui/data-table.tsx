import { isValidElement, useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  ArrowDown,
  ArrowUp,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronsRight,
  ChevronsUpDown,
  ChevronUp,
  LayoutGrid,
  Table2,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import { DASH } from '@/lib/format'
import { Button } from './button'
import { EmptyState } from './feedback'

export interface Column<T> {
  key: string
  header: ReactNode
  cell: (row: T) => ReactNode
  /** Value used for sorting; omit to make the column unsortable. */
  sort?: (row: T) => string | number | null | undefined
  align?: 'left' | 'right'
  mono?: boolean
  className?: string
  /** Hide below this breakpoint to keep small screens readable ('2xl' = 1536 px: wide screens only). */
  hideBelow?: 'sm' | 'md' | 'lg' | 'xl' | '2xl' | '3xl'
  /** Stays in view when the table scrolls sideways (use on the first column only). */
  sticky?: boolean
  /** The first click sorts biggest first (e.g. data used). */
  sortDescFirst?: boolean
  /** The name in the toolbar's "Sort by" list when the header isn't plain text (default: the header's text). */
  sortLabel?: string
  /**
   * Takes the width the other columns leave, so it never makes the table wider than its card. Give the column a
   * minimum width in `className` (e.g. `min-w-30`; below that the table scrolls sideways as usual) and let its
   * content cut itself with "…" (`block truncate`), with the full value in a title or a popover.
   */
  fill?: boolean
}

/** A column's name for the "Sort by" list: sortLabel, a text header, or a header element's `label` prop (e.g. Hint). */
function sortName<T>(c: Column<T>): string {
  if (c.sortLabel) return c.sortLabel
  if (typeof c.header === 'string') return c.header
  if (isValidElement<{ label?: unknown }>(c.header) && typeof c.header.props.label === 'string') return c.header.props.label
  return c.key.charAt(0).toUpperCase() + c.key.slice(1).replace(/_/g, ' ')
}

const hideCls = { sm: 'max-sm:hidden', md: 'max-md:hidden', lg: 'max-lg:hidden', xl: 'max-xl:hidden', '2xl': 'max-2xl:hidden', '3xl': 'max-[1919px]:hidden' } as const

/** One look for "no value" in every table: the em dash in the normal font (a mono column made it look like "–"). */
function emptyCell(v: ReactNode): ReactNode {
  return v === DASH ? <span className="font-sans text-subtle">{DASH}</span> : v
}
// Pinned to the left edge of the scroll box, with a hairline on its right so scrolled cells pass under it.
const stickyCls = 'sticky left-0 shadow-[inset_-1px_0_0_var(--border)]'
// A "fill" column: 100% width with a zero max-width takes only the space the other columns leave.
const fillCls = 'w-full max-w-0'

/** True while the table is wider than its scroll box (phones, or many columns): then a hint says it scrolls
 *  sideways, so action columns past the edge are not missed (QA 2026-10-04). */
function useSideOverflow(): [(el: HTMLDivElement | null) => void, boolean] {
  const [el, setEl] = useState<HTMLDivElement | null>(null)
  const [overflow, setOverflow] = useState(false)
  useEffect(() => {
    if (!el || typeof ResizeObserver === 'undefined') return
    const check = () => setOverflow(el.scrollWidth > el.clientWidth + 1)
    const ro = new ResizeObserver(check)
    ro.observe(el)
    if (el.firstElementChild) ro.observe(el.firstElementChild) // the table: rows arriving change its width
    check()
    return () => ro.disconnect()
  }, [el])
  return [setEl, overflow]
}

const PAGE_SIZES = [25, 50, 100]
const ALL = 0 // page-size value for "All"
type View = 'table' | 'cards'

/** What a list remembers per page: its page size and Cards / Table view. Storage may throw (private window, blocked). */
function readPrefs(key: string): { size?: number; view?: View } {
  try {
    const raw = window.localStorage.getItem(key)
    if (!raw) return {}
    const v = JSON.parse(raw) as { size?: unknown; view?: unknown }
    return {
      size: typeof v.size === 'number' && v.size >= 0 ? v.size : undefined,
      view: v.view === 'cards' || v.view === 'table' ? v.view : undefined,
    }
  } catch {
    return {}
  }
}
function writePrefs(key: string, prefs: { size: number; view: View }) {
  try {
    window.localStorage.setItem(key, JSON.stringify(prefs))
  } catch {
    /* not remembered; the list still works */
  }
}
/** A cell with nothing to show: left out of a card (the table shows the dash instead). */
function isBlank(v: ReactNode): boolean {
  return v === null || v === undefined || v === false || v === '' || v === DASH
}
/** Action columns have no header text; they go to the card's top-right corner instead of a "label: value" line. */
function isActionColumn<T>(c: Column<T>): boolean {
  return c.header === null || c.header === undefined || c.header === false || c.header === '' || /^(actions?|menu)$/i.test(c.key)
}

export function DataTable<T>({
  rows,
  columns,
  rowKey,
  onRowClick,
  loading,
  empty,
  pageSize = 50,
  initialSort,
  selectedKey,
  caption,
  rowLinked = false,
  storageKey,
  listId,
}: {
  /** Where the page size and the Cards / Table choice are remembered. Default: the route path (+ `listId`). */
  storageKey?: string
  /** Tells two lists on one page apart when `storageKey` is not given. */
  listId?: string
  rows: T[] | undefined
  columns: Column<T>[]
  rowKey: (row: T) => string | number
  onRowClick?: (row: T) => void
  /**
   * A cell of each row has a real link that does the same as clicking the row (open in a new tab, keyboard).
   * The row stays clickable with the mouse but is not a second tab stop.
   */
  rowLinked?: boolean
  loading?: boolean
  empty?: ReactNode
  pageSize?: number
  initialSort?: { key: string; dir: 'asc' | 'desc' }
  selectedKey?: string | number | null
  caption?: string
}) {
  const [sort, setSort] = useState(initialSort ?? null)
  const [page, setPage] = useState(0)
  const prefKey = storageKey ?? `orbit.list:${typeof window === 'undefined' ? '' : window.location.pathname}${listId ? `#${listId}` : ''}`
  // `pageSize` is the list's default; a remembered choice wins. 0 = All.
  const [size, setSize] = useState<number>(() => readPrefs(prefKey).size ?? pageSize)
  const [view, setView] = useState<View>(() => readPrefs(prefKey).view ?? 'table')
  const hasSticky = columns.some((c) => c.sticky)
  const sortable = columns.filter((c) => c.sort)
  const [scrollRef, sideways] = useSideOverflow()

  const sorted = useMemo(() => {
    if (!rows) return []
    if (!sort) return rows
    const col = columns.find((c) => c.key === sort.key)
    if (!col?.sort) return rows
    const get = col.sort
    const dir = sort.dir === 'asc' ? 1 : -1
    return [...rows].sort((a, b) => {
      const va = get(a)
      const vb = get(b)
      if (va === vb) return 0
      if (va === null || va === undefined) return 1
      if (vb === null || vb === undefined) return -1
      if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * dir
      return String(va).localeCompare(String(vb), undefined, { numeric: true }) * dir
    })
  }, [rows, sort, columns])

  const perPage = size === ALL ? Math.max(1, sorted.length) : size
  const pages = Math.max(1, Math.ceil(sorted.length / perPage))
  const safePage = Math.min(page, pages - 1)
  const visible = sorted.slice(safePage * perPage, safePage * perPage + perPage)
  const sizeOptions = PAGE_SIZES.includes(pageSize) || pageSize <= 0 ? PAGE_SIZES : [...PAGE_SIZES, pageSize].sort((a, b) => a - b)

  function choose(next: { size?: number; view?: View }) {
    const s = next.size ?? size
    const v = next.view ?? view
    setSize(s)
    setView(v)
    setPage(0)
    writePrefs(prefKey, { size: s, view: v })
  }

  function toggleSort(key: string) {
    setPage(0)
    const first = columns.find((c) => c.key === key)?.sortDescFirst ? 'desc' : 'asc'
    setSort((s) => (s?.key === key ? { key, dir: s.dir === 'asc' ? 'desc' : 'asc' } : { key, dir: first }))
  }

  return (
    <div className="min-w-0">
      {rows && rows.length > 0 ? (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-1.5 text-xs text-muted" data-list-toolbar>
          <span>
            {safePage * perPage + 1}–{Math.min(sorted.length, (safePage + 1) * perPage)} of {sorted.length}
          </span>
          <div className="flex flex-wrap items-center gap-2">
            {/* "Sort by": the same sort as clicking a column header, also usable in Cards view and when the header
                row is scrolled away. Only when the list has more than one sortable column. */}
            {sortable.length > 1 ? (
              <div className="flex items-center gap-1">
                <label className="flex items-center gap-1.5">
                  Sort by
                  <select
                    aria-label="Sort by"
                    value={sort?.key ?? ''}
                    onChange={(e) => {
                      const key = e.target.value
                      setPage(0)
                      if (!key) {
                        setSort(null)
                        return
                      }
                      setSort({ key, dir: columns.find((c) => c.key === key)?.sortDescFirst ? 'desc' : 'asc' })
                    }}
                    className="h-7 max-w-40 rounded-md border border-border bg-surface px-1.5 text-xs text-text"
                  >
                    {sort ? null : <option value="">Default order</option>}
                    {sortable.map((c) => (
                      <option key={c.key} value={c.key}>
                        {sortName(c)}
                      </option>
                    ))}
                  </select>
                </label>
                {sort ? (
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={sort.dir === 'asc' ? 'Sorted lowest first: switch to highest first' : 'Sorted highest first: switch to lowest first'}
                    title={sort.dir === 'asc' ? 'Lowest / A first' : 'Highest / Z first'}
                    onClick={() => {
                      setPage(0)
                      setSort((s) => (s ? { ...s, dir: s.dir === 'asc' ? 'desc' : 'asc' } : s))
                    }}
                  >
                    {sort.dir === 'asc' ? <ArrowUp className="size-3.5" /> : <ArrowDown className="size-3.5" />}
                  </Button>
                ) : null}
              </div>
            ) : null}
            <label className="flex items-center gap-1.5">
              Rows
              <select
                aria-label="Rows per page"
                value={size}
                onChange={(e) => choose({ size: Number(e.target.value) })}
                className="h-7 rounded-md border border-border bg-surface px-1.5 text-xs text-text"
              >
                {sizeOptions.map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
                <option value={ALL}>All</option>
              </select>
            </label>
            <div role="group" aria-label="View" className="flex gap-0.5 rounded-md border border-border p-0.5">
              {(
                [
                  ['table', 'Table', Table2],
                  ['cards', 'Cards', LayoutGrid],
                ] as const
              ).map(([v, label, Icon]) => (
                <Button
                  key={v}
                  size="sm"
                  variant={view === v ? 'secondary' : 'ghost'}
                  aria-pressed={view === v}
                  onClick={() => choose({ view: v })}
                  className="h-6 gap-1 px-2 text-xs"
                >
                  <Icon className="size-3.5" aria-hidden />
                  {label}
                </Button>
              ))}
            </div>
            {pages > 1 ? (
              <div className="flex gap-1">
                <Button size="icon-sm" variant="ghost" aria-label="Previous page" disabled={safePage === 0} onClick={() => setPage(safePage - 1)}>
                  <ChevronLeft />
                </Button>
                <Button
                  size="icon-sm"
                  variant="ghost"
                  aria-label="Next page"
                  disabled={safePage >= pages - 1}
                  onClick={() => setPage(safePage + 1)}
                >
                  <ChevronRight />
                </Button>
              </div>
            ) : null}
          </div>
        </div>
      ) : null}
      {view === 'table' && sideways ? (
        <p className="flex items-center gap-1 border-b border-border px-3 py-1 text-xs text-subtle" aria-hidden data-scroll-hint>
          <ChevronsRight className="size-3.5 shrink-0" />
          Scroll sideways to see every column
        </p>
      ) : null}
      {view === 'cards' ? (
        <div className="grid grid-cols-1 gap-2 p-2 sm:grid-cols-2 xl:grid-cols-3">
          {loading && !rows
            ? Array.from({ length: 4 }).map((_, i) => <div key={i} className="skeleton h-24 rounded-md" />)
            : visible.map((row) => {
                const k = rowKey(row)
                const selected = selectedKey !== undefined && selectedKey === k
                const [first, ...rest] = columns
                const actions = rest.filter(isActionColumn)
                const fields = rest.filter((c) => !isActionColumn(c))
                return (
                  <div
                    key={k}
                    data-card
                    onClick={onRowClick ? () => onRowClick(row) : undefined}
                    onKeyDown={
                      onRowClick && !rowLinked
                        ? (e) => {
                            if (e.key === 'Enter' && e.target === e.currentTarget) onRowClick(row)
                          }
                        : undefined
                    }
                    tabIndex={onRowClick && !rowLinked ? 0 : undefined}
                    className={cn(
                      'min-w-0 rounded-md border border-border bg-surface p-3 text-sm transition-colors duration-[120ms]',
                      onRowClick && 'cursor-pointer hover:bg-surface-2',
                      selected && 'bg-surface-3 shadow-[inset_2px_0_0_var(--primary)]',
                    )}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 break-words font-medium">{first ? emptyCell(first.cell(row)) : null}</div>
                      {actions.length > 0 ? <div className="flex shrink-0 items-center gap-1">{actions.map((c) => <span key={c.key}>{c.cell(row)}</span>)}</div> : null}
                    </div>
                    <dl className="mt-2 space-y-1">
                      {fields.map((c) => {
                        const v = c.cell(row)
                        if (isBlank(v)) return null
                        return (
                          <div key={c.key} className="flex min-w-0 items-baseline gap-2">
                            <dt className="w-2/5 max-w-36 shrink-0 text-xs text-muted">{c.header}</dt>
                            <dd className={cn('min-w-0 flex-1 break-words', c.mono && 'font-mono text-[12.5px]')}>{v}</dd>
                          </div>
                        )
                      })}
                    </dl>
                  </div>
                )
              })}
        </div>
      ) : (
      <div ref={scrollRef} className="overflow-x-auto">
        <table className="w-full border-collapse text-sm">
          {caption ? <caption className="sr-only">{caption}</caption> : null}
          <thead>
            <tr className="border-b border-border bg-surface-2">
              {columns.map((c) => {
                const active = sort?.key === c.key
                const Icon = !c.sort ? null : !active ? ChevronsUpDown : sort.dir === 'asc' ? ChevronUp : ChevronDown
                return (
                  <th
                    key={c.key}
                    scope="col"
                    aria-sort={active ? (sort.dir === 'asc' ? 'ascending' : 'descending') : undefined}
                    className={cn(
                      'sticky top-0 h-9 whitespace-nowrap bg-surface-2 px-3 text-left text-xs font-medium text-muted',
                      c.align === 'right' && 'text-right',
                      c.fill && fillCls,
                      c.hideBelow && hideCls[c.hideBelow],
                      c.sticky && stickyCls,
                      c.sticky && 'z-[2]',
                    )}
                  >
                    {c.sort ? (
                      <button
                        type="button"
                        onClick={() => toggleSort(c.key)}
                        className={cn('inline-flex items-center gap-1 hover:text-text', active && 'text-text')}
                      >
                        {c.header}
                        {Icon ? <Icon className="size-3.5" aria-hidden /> : null}
                      </button>
                    ) : (
                      c.header
                    )}
                  </th>
                )
              })}
            </tr>
          </thead>
          <tbody>
            {loading && !rows
              ? Array.from({ length: 8 }).map((_, i) => (
                  <tr key={i} className="h-9 border-b border-border">
                    {columns.map((c) => (
                      <td key={c.key} className={cn('px-3', c.hideBelow && hideCls[c.hideBelow])}>
                        <div className="skeleton h-3.5 w-3/4" />
                      </td>
                    ))}
                  </tr>
                ))
              : visible.map((row) => {
                  const k = rowKey(row)
                  const selected = selectedKey !== undefined && selectedKey === k
                  return (
                    <tr
                      key={k}
                      onClick={onRowClick ? () => onRowClick(row) : undefined}
                      onKeyDown={
                        onRowClick && !rowLinked
                          ? (e) => {
                              if (e.key === 'Enter') onRowClick(row)
                            }
                          : undefined
                      }
                      tabIndex={onRowClick && !rowLinked ? 0 : undefined}
                      className={cn(
                        'h-9 border-b border-border transition-colors duration-[120ms]',
                        // A sticky cell takes the row's colour (bg-inherit), so the row needs a solid one.
                        hasSticky && 'bg-surface',
                        onRowClick && 'cursor-pointer hover:bg-surface-2',
                        selected && 'bg-surface-3 shadow-[inset_2px_0_0_var(--primary)]',
                      )}
                    >
                      {columns.map((c) => (
                        <td
                          key={c.key}
                          className={cn(
                            'whitespace-nowrap px-3 py-1.5',
                            c.align === 'right' && 'text-right',
                            c.fill && fillCls,
                            c.mono && 'font-mono text-[12.5px]',
                            c.hideBelow && hideCls[c.hideBelow],
                            c.sticky && stickyCls,
                            c.sticky && 'z-[1] bg-inherit',
                            c.className,
                          )}
                        >
                          {emptyCell(c.cell(row))}
                        </td>
                      ))}
                    </tr>
                  )
                })}
          </tbody>
        </table>
      </div>
      )}
      {!loading && rows && rows.length === 0 ? (empty ?? <EmptyState title="Nothing found" />) : null}
    </div>
  )
}
