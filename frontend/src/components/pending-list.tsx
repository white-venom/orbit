// T5: one list section of the Pending page ("Waiting for approval", "Unknown devices"): a header that opens and closes
// the list like a dropdown (with its count; remembered per browser), a search over every visible value, filters in a
// popover with a chip bar and "Clear", click-to-sort columns (DataTable) and a per-row actions menu (RowActionsMenu).
import { useEffect, useId, useState, type ReactNode } from 'react'
import * as Dropdown from '@radix-ui/react-dropdown-menu'
import { ChevronRight, Filter, MoreHorizontal, Search, X } from 'lucide-react'
import {
  activeChips,
  applyFilters,
  EMPTY_FILTERS,
  filterOptions,
  isFiltered,
  matchesWords,
  readOpen,
  withoutChip,
  writeOpen,
  type DateFilterDef,
  type FilterDef,
  type FilterState,
} from '@/lib/list-filters'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState } from '@/components/ui/feedback'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { Popover } from '@/components/ui/popover'

function storage(): Storage | null {
  try {
    return typeof window !== 'undefined' ? window.localStorage : null
  } catch {
    return null
  }
}

export function PendingListSection<T>({
  id,
  title,
  description,
  headerActions,
  toolbarExtra,
  rows,
  loading,
  searchText,
  searchLabel,
  filters,
  date,
  columns,
  rowKey,
  onRowClick,
  caption,
  empty,
  noMatchTitle,
  onVisibleChange,
  onSearchChange,
  footer,
  pageFilter,
  initialSort,
}: {
  /** Remembers the open / closed state per browser. */
  id: string
  title: string
  description?: ReactNode
  /** Shown in the header while the list is open (e.g. the bulk actions for the selected rows). */
  headerActions?: ReactNode
  /** More controls in the toolbar, after the filters. */
  toolbarExtra?: ReactNode
  rows: T[] | undefined
  loading?: boolean
  searchText: (row: T) => string
  searchLabel: string
  filters: FilterDef<T>[]
  date?: DateFilterDef<T> | null
  columns: Column<T>[]
  rowKey: (row: T) => string | number
  onRowClick?: (row: T) => void
  caption: string
  /** The list has no rows at all. */
  empty: ReactNode
  noMatchTitle: string
  /** The keys of the rows the search and the filters leave (bulk actions act on these only); called when they change. */
  onVisibleChange?: (keys: (string | number)[]) => void
  /** The search box's text, whenever it changes (the page's PDF export starts from it). */
  onSearchChange?: (q: string) => void
  footer?: ReactNode
  /** A filter the page keeps (e.g. a checkbox in the toolbar): the rows it keeps, its chip, and how Clear turns it off. */
  pageFilter?: { keep: (row: T) => boolean; chip: string; clear: () => void } | null
  initialSort?: { key: string; dir: 'asc' | 'desc' }
}) {
  const [open, setOpen] = useState(() => readOpen(id, storage()))
  const [q, setQ] = useState('')
  const [state, setState] = useState<FilterState>(EMPTY_FILTERS)
  const bodyId = useId()
  const all = rows ?? []
  // Cheap for a few hundred rows; the filters and the search text depend on the page's data, so no memo.
  const visible = applyFilters(all, filters, date ?? null, state).filter(
    (r) => (!pageFilter || pageFilter.keep(r)) && matchesWords(searchText(r), q),
  )
  const keys = visible.map(rowKey)
  const keyText = keys.join('\u0001')
  useEffect(() => {
    onVisibleChange?.(keys)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only when the visible rows change
  }, [keyText])
  useEffect(() => {
    onSearchChange?.(q)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only when the search text changes
  }, [q])

  const toggle = () => {
    setOpen((o) => {
      writeOpen(id, !o, storage())
      return !o
    })
  }
  const chips = activeChips(filters, date ?? null, state)
  const searching = q.trim() !== ''
  const narrowed = searching || isFiltered(state) || !!pageFilter
  const clear = () => {
    setQ('')
    setState(EMPTY_FILTERS)
    pageFilter?.clear()
  }
  const count = narrowed && rows ? `${visible.length} of ${all.length}` : String(all.length)

  return (
    <section className="rounded-lg border border-border bg-surface" aria-labelledby={`${bodyId}-title`}>
      {/* Title and tools share one quiet block; the only hairline sits above the table. */}
      <div className="flex min-h-11 flex-wrap items-center justify-between gap-x-3 gap-y-2 px-4 pb-1 pt-2">
        <div className="min-w-0 flex-[1_1_12rem]">
          <h2 id={`${bodyId}-title`} className="text-md font-medium">
            <button
              type="button"
              aria-expanded={open}
              aria-controls={bodyId}
              onClick={toggle}
              className="-ml-1 inline-flex max-w-full items-center gap-2 rounded-sm px-1 text-left max-sm:min-h-11 hover:text-link focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring"
            >
              <ChevronRight className={cn('size-4 shrink-0 text-subtle transition-transform duration-[120ms]', open && 'rotate-90')} aria-hidden />
              <span className="truncate">{title}</span>
              <span className="inline-flex h-5 shrink-0 items-center rounded-sm bg-surface-3 px-1.5 text-xs font-medium text-muted">
                <span className="sr-only">(</span>
                {rows ? count : '…'}
                <span className="sr-only">)</span>
              </span>
            </button>
          </h2>
          {description ? <p className="text-xs text-subtle">{description}</p> : null}
        </div>
        {open && headerActions ? <div className="flex max-w-full shrink-0 flex-wrap items-center gap-2">{headerActions}</div> : null}
      </div>
      <div id={bodyId} hidden={!open}>
        {open ? (
          <>
            <div className={cn('flex flex-wrap items-center gap-2 px-4 pb-3 pt-2', !narrowed && 'border-b border-border')}>
              <div className="relative w-full sm:w-72">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
                <Input type="search" aria-label={searchLabel} placeholder="Search…" className="pl-8 max-sm:h-11" value={q} onChange={(e) => setQ(e.target.value)} />
              </div>
              {filters.length || date ? (
                <FiltersPopover title={`Filter: ${title}`} rows={all} filters={filters} date={date ?? null} state={state} onChange={setState} />
              ) : null}
              {toolbarExtra}
            </div>
            {narrowed ? (
              <div className="flex flex-wrap items-center gap-1.5 border-b border-border px-4 pb-3" role="group" aria-label={`Active filters: ${title}`}>
                {searching ? <FilterChip label={`Search: “${q.trim()}”`} onRemove={() => setQ('')} /> : null}
                {pageFilter ? <FilterChip label={pageFilter.chip} onRemove={pageFilter.clear} /> : null}
                {chips.map((c) => (
                  <FilterChip key={c.key} label={c.label} onRemove={() => setState((s) => withoutChip(s, c.key))} />
                ))}
                <Button size="sm" variant="ghost" onClick={clear}>
                  Clear
                </Button>
              </div>
            ) : null}
            <DataTable
              caption={caption}
              rows={rows ? visible : undefined}
              loading={loading}
              columns={columns}
              rowKey={rowKey}
              onRowClick={onRowClick}
              initialSort={initialSort}
              empty={
                narrowed && all.length > 0 ? (
                  <EmptyState
                    icon={<Search />}
                    title={noMatchTitle}
                    action={
                      <Button size="sm" onClick={clear}>
                        Clear the search and filters
                      </Button>
                    }
                  />
                ) : (
                  empty
                )
              }
            />
            {footer}
          </>
        ) : null}
      </div>
    </section>
  )
}

function FilterChip({ label, onRemove }: { label: string; onRemove: () => void }) {
  return (
    <span className="inline-flex h-6 max-w-full items-center gap-1 rounded-sm bg-surface-2 pl-2 pr-0.5 text-xs text-text max-sm:h-9">
      <span className="truncate">{label}</span>
      <button
        type="button"
        aria-label={`Remove ${label}`}
        onClick={onRemove}
        className="inline-flex size-5 shrink-0 items-center justify-center rounded-sm text-muted max-sm:size-8 hover:bg-surface-3 hover:text-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring"
      >
        <X className="size-3.5" aria-hidden />
      </button>
    </span>
  )
}

function FiltersPopover<T>({
  title,
  rows,
  filters,
  date,
  state,
  onChange,
}: {
  title: string
  rows: T[]
  filters: FilterDef<T>[]
  date: DateFilterDef<T> | null
  state: FilterState
  onChange: (s: FilterState) => void
}) {
  const n = activeChips(filters, date, state).length
  return (
    <Popover
      title={title}
      align="start"
      trigger={
        <Button size="sm" icon={<Filter />} className="max-sm:h-11" aria-label={n ? `Filters (${n} on)` : 'Filters'}>
          Filters{n ? ` (${n})` : ''}
        </Button>
      }
    >
      <div className="flex flex-col gap-3 p-3">
        {filters.map((def) => {
          const options = filterOptions(rows, def)
          const value = state.values[def.key] ?? ''
          return (
            <Field key={def.key} label={def.label}>
              {(p) => (
                <NativeSelect
                  {...p}
                  value={value}
                  className="h-8 text-sm"
                  onChange={(e) => onChange({ ...state, values: { ...state.values, [def.key]: e.target.value } })}
                >
                  <option value="">Any</option>
                  {/* A value no row has any more (after an approval) stays selectable until it is cleared. */}
                  {value && !options.some((o) => o.value === value) ? <option value={value}>{value} (0)</option> : null}
                  {options.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label} ({o.count})
                    </option>
                  ))}
                </NativeSelect>
              )}
            </Field>
          )
        })}
        {date ? (
          <div className="grid grid-cols-2 gap-2">
            <Field label={`${date.label} from`}>
              {(p) => (
                <Input {...p} type="date" className="text-sm" value={state.from} max={state.to || undefined} onChange={(e) => onChange({ ...state, from: e.target.value })} />
              )}
            </Field>
            <Field label={`${date.label} to`}>
              {(p) => (
                <Input {...p} type="date" className="text-sm" value={state.to} min={state.from || undefined} onChange={(e) => onChange({ ...state, to: e.target.value })} />
              )}
            </Field>
          </div>
        ) : null}
      </div>
    </Popover>
  )
}

export interface RowAction {
  key: string
  label: string
  icon?: ReactNode
  onSelect: () => void
  danger?: boolean
  disabled?: boolean
}

const itemCls =
  'flex h-8 cursor-pointer select-none items-center gap-2 rounded-sm px-2 outline-none data-[disabled]:cursor-not-allowed data-[disabled]:opacity-50 data-[highlighted]:bg-surface-2'

/** The "⋯" menu of a row: every action for it (keyboard: Enter / Space opens it, arrows move, Escape closes). */
export function RowActionsMenu({ label, actions }: { label: string; actions: RowAction[] }) {
  if (actions.length === 0) return null
  return (
    <Dropdown.Root modal={false}>
      <Dropdown.Trigger asChild>
        <Button size="icon-sm" variant="ghost" aria-label={label} onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
          <MoreHorizontal />
        </Button>
      </Dropdown.Trigger>
      <Dropdown.Portal>
        <Dropdown.Content
          align="end"
          sideOffset={6}
          collisionPadding={16}
          onClick={(e) => e.stopPropagation()}
          className="z-50 min-w-56 max-w-[calc(100vw-32px)] rounded-md border border-border bg-surface p-1 text-base shadow-pop"
        >
          {actions.map((a) => (
            <Dropdown.Item
              key={a.key}
              disabled={a.disabled}
              className={cn(itemCls, a.danger && 'text-crit')}
              onSelect={() => a.onSelect()}
            >
              {a.icon ? <span className="flex size-4 shrink-0 items-center justify-center text-subtle [&_svg]:size-4" aria-hidden>{a.icon}</span> : null}
              <span className="truncate">{a.label}</span>
            </Dropdown.Item>
          ))}
        </Dropdown.Content>
      </Dropdown.Portal>
    </Dropdown.Root>
  )
}
