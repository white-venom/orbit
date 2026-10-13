// The Export dialog (T9): pick sections and fields, change the filters, page and title, see the real PDF, save it.
// Loaded only when an Export button is clicked; the PDF is built in a worker (lib/export/pdf.worker.ts).
import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import * as D from '@radix-ui/react-dialog'
import { keepPreviousData, useQueries, useQuery } from '@tanstack/react-query'
import {
  AlertTriangle,
  ChevronDown,
  Download,
  Eye,
  FileText,
  Loader2,
  RectangleHorizontal,
  RectangleVertical,
  RotateCcw,
  SlidersHorizontal,
  X,
} from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { cn } from '@/lib/utils'
import { formatNumber } from '@/lib/format'
import type { Branch, Permission } from '@/lib/types'
import { exportApi, loadSpec, type ExportPage } from '@/lib/export/registry'
import {
  availableSections,
  buildDocument,
  exportFileName,
  filterSummary,
  initialFilters,
  loadChoice,
  pickedFields,
  PREVIEW_ROWS,
  ROW_CAP,
  saveChoice,
  sectionCounts,
  setAllFields,
  setField,
  setSectionOn,
  type BuiltDocument,
  type Rights,
} from '@/lib/export/model'
import { PdfMaker, saveFile } from '@/lib/export/pdf-client'
import type {
  ExportChoice,
  ExportFilter,
  ExportFilterOption,
  ExportSection,
  ExportSpec,
  FilterValues,
  Orientation,
  PageParams,
} from '@/lib/export/types'
import { Button } from '@/components/ui/button'
import { Checkbox, Input, NativeSelect } from '@/components/ui/form'
import { ErrorState, Skeleton } from '@/components/ui/feedback'
import { useToast } from '@/components/ui/toast'
import { PdfPreview } from './pdf-preview'

/** A value that follows `value` after it stopped changing for `ms`. */
function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return v
}

const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e))

/** Arrow keys, Home and End move the choice of a tab list or radio group, and the focus with it. */
function arrowKeys<T extends string>(e: KeyboardEvent, values: readonly T[], current: T, set: (v: T) => void, idPrefix: string) {
  const i = values.indexOf(current)
  const next =
    e.key === 'ArrowRight' || e.key === 'ArrowDown'
      ? (i + 1) % values.length
      : e.key === 'ArrowLeft' || e.key === 'ArrowUp'
        ? (i - 1 + values.length) % values.length
        : e.key === 'Home'
          ? 0
          : e.key === 'End'
            ? values.length - 1
            : -1
  if (next < 0) return
  e.preventDefault()
  set(values[next])
  document.getElementById(`${idPrefix}-${values[next]}`)?.focus()
}

export function ExportDialog({ page, params, onClose }: { page: ExportPage; params: PageParams; onClose: () => void }) {
  const spec = useQuery({ queryKey: ['export-spec', page], queryFn: () => loadSpec(page), staleTime: Infinity, retry: false })
  return (
    <D.Root open onOpenChange={(v) => (!v ? onClose() : undefined)}>
      <D.Portal>
        <D.Overlay className="fixed inset-0 z-40 bg-overlay" />
        <D.Content
          className="fixed left-1/2 top-1/2 z-50 flex h-[calc(100dvh-24px)] max-h-[920px] w-[calc(100vw-24px)] max-w-[1240px] -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-lg border border-border bg-surface shadow-dialog"
          aria-describedby="export-dialog-desc"
          data-testid="export-dialog"
        >
          {spec.data ? (
            <ExportBody spec={spec.data} params={params} onClose={onClose} />
          ) : (
            <>
              <DialogHead title="Export to PDF" subtitle="Loading…" />
              <div className="flex-1 p-5">
                {spec.isError ? <ErrorState error={spec.error} onRetry={() => void spec.refetch()} /> : <Skeleton className="h-64 w-full" />}
              </div>
            </>
          )}
        </D.Content>
      </D.Portal>
    </D.Root>
  )
}

function DialogHead({ title, subtitle }: { title: string; subtitle: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-4 border-b border-border px-5 py-3.5">
      <div className="flex min-w-0 items-center gap-3">
        <span className="flex size-8 shrink-0 items-center justify-center rounded-md bg-info-soft text-info" aria-hidden>
          <FileText className="size-4" />
        </span>
        <div className="min-w-0">
          <D.Title className="text-md font-semibold">{title}</D.Title>
          <D.Description id="export-dialog-desc" className="truncate text-sm text-muted">
            {subtitle}
          </D.Description>
        </div>
      </div>
      <D.Close asChild>
        <Button variant="ghost" size="icon-sm" aria-label="Close">
          <X />
        </Button>
      </D.Close>
    </div>
  )
}

type Saving = { pct: number } | null
const TABS = ['options', 'preview'] as const
const ORIENTATIONS: readonly Orientation[] = ['portrait', 'landscape']

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function ExportBody({ spec, params, onClose }: { spec: ExportSpec<any>; params: PageParams; onClose: () => void }) {
  const { user, isSuperAdmin } = useAuth()
  const toast = useToast()
  // The user's rights as a stable value (useAuth's can() is a new function on every render).
  const rights = useMemo<Rights>(
    () => ({ can: (p: Permission) => isSuperAdmin || !!user?.permissions.includes(p), isSuperAdmin }),
    [user, isSuperAdmin],
  )

  const [choice, setChoiceState] = useState<ExportChoice>(() => loadChoice(spec))
  const setChoice = (c: ExportChoice) => {
    setChoiceState(c)
    saveChoice(spec.page, c)
  }
  // The page's filters (its own and its parts'), then each filter's default.
  const pageFilters = useMemo(() => initialFilters(spec, params), [spec, params])
  const [filters, setFilters] = useState<FilterValues>(pageFilters)
  const appliedFilters = useDebounced(filters, 450)
  const [titleEdit, setTitleEdit] = useState<string | null>(null)
  const [note, setNote] = useState('')
  const previewNote = useDebounced(note, 500)
  const previewTitle = useDebounced(titleEdit, 500)
  const [tab, setTab] = useState<(typeof TABS)[number]>('options')
  const [loadText, setLoadText] = useState<string | null>(null)
  const [saving, setSaving] = useState<Saving>(null)
  // The file name's date: the day the dialog was opened (India time).
  const [openedAt] = useState(() => Date.now())
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  // ---- data ----
  const data = useQuery({
    queryKey: ['export-data', spec.page, params, appliedFilters],
    queryFn: ({ signal }) => spec.load({ params, filters: appliedFilters, signal, progress: setLoadText, rights }),
    placeholderData: keepPreviousData,
    staleTime: 30_000,
    retry: false,
  })
  // The loader's progress line ("Loading devices: 500 of 1,204") only while it loads.
  const loading = data.isFetching ? loadText : null
  const needsTree = (spec.filters ?? []).some((f) => f.type === 'branch' || f.type === 'room')
  const tree = useQuery({ queryKey: ['tree'], queryFn: api.tree, enabled: needsTree, staleTime: 60_000 })
  const optionFilters = (spec.filters ?? []).filter((f): f is Extract<ExportFilter, { type: 'select' }> => f.type === 'select' && !!f.loadOptions)
  const optionQueries = useQueries({
    queries: optionFilters.map((f) => ({
      queryKey: ['export-options', spec.page, f.key],
      queryFn: () => f.loadOptions!(),
      staleTime: 5 * 60_000,
      retry: false,
    })),
  })
  const loadedOptions: Record<string, ExportFilterOption[]> = {}
  optionFilters.forEach((f, i) => {
    loadedOptions[f.key] = optionQueries[i]?.data ?? []
  })
  const optionsKey = JSON.stringify(loadedOptions)
  const info = useQuery({ queryKey: ['export-info'], queryFn: exportApi.info, staleTime: 5 * 60_000, retry: false })

  const sections = useMemo(() => {
    try {
      return availableSections(spec, rights, data.data)
    } catch {
      return availableSections(spec, rights)
    }
  }, [spec, rights, data.data])
  const fromData = <T,>(fn: ((d: unknown, p: PageParams) => T | undefined) | undefined, fallback: T): T => {
    if (!data.data || !fn) return fallback
    try {
      return fn(data.data, params) ?? fallback
    } catch {
      return fallback
    }
  }
  const autoTitle = fromData(spec.titleFrom, spec.title)
  const title = titleEdit ?? autoTitle
  const subtitle = fromData<string | null>(spec.subtitleFrom, null)
  const fileName = exportFileName(spec.page, openedAt, fromData<string | null>(spec.fileNameFrom, null))

  // ---- the preview document (first rows of each table) ----
  const generatedBy = user ? user.full_name || user.username : 'Unknown'
  const summary = useMemo(
    () => filterSummary(spec, appliedFilters, tree.data, JSON.parse(optionsKey) as Record<string, ExportFilterOption[]>),
    [spec, appliedFilters, tree.data, optionsKey],
  )
  const previewDoc = useMemo((): { built: BuiltDocument | null; error: string | null } => {
    if (!data.data) return { built: null, error: null }
    try {
      const built = buildDocument(spec, data.data, choice, appliedFilters, rights, {
        title: previewTitle ?? autoTitle,
        subtitle,
        note: previewNote,
        firm: info.data?.firm_name,
        generatedBy,
        // The preview shows when its data was loaded; the saved file gets the time it is saved.
        generatedAt: data.dataUpdatedAt,
        filters: summary,
        rowLimit: PREVIEW_ROWS,
        preview: true,
      })
      return { built, error: null }
    } catch (e) {
      return { built: null, error: errorText(e) }
    }
  }, [spec, data.data, data.dataUpdatedAt, choice, appliedFilters, rights, previewTitle, autoTitle, subtitle, previewNote, info.data, generatedBy, summary])

  // One PDF worker for as long as the dialog is open.
  const maker = useRef<PdfMaker | null>(null)
  useEffect(() => {
    const m = new PdfMaker()
    maker.current = m
    return () => {
      m.dispose()
      if (maker.current === m) maker.current = null
    }
  }, [])

  const [preview, setPreview] = useState<{ bytes: Uint8Array; pages: number } | null>(null)
  const [previewBusy, setPreviewBusy] = useState(false)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [shownPages, setShownPages] = useState<number | null>(null)
  const isSaving = !!saving
  useEffect(() => {
    const m = maker.current
    // While a file is being built, the preview waits (its options are locked anyway).
    if (!previewDoc.built || !m || isSaving) return
    const doc = previewDoc.built.doc
    let stale = false
    setPreviewBusy(true)
    m.dropQueued()
    const t = setTimeout(() => {
      m.render(doc).then(
        (r) => {
          if (stale) return
          setPreview(r)
          setPreviewError(null)
          setPreviewBusy(false)
        },
        (e: unknown) => {
          if (stale || (e instanceof DOMException && e.name === 'AbortError')) return
          setPreviewError(errorText(e))
          setPreviewBusy(false)
        },
      )
    }, 200)
    return () => {
      stale = true
      clearTimeout(t)
    }
  }, [previewDoc, isSaving])

  // ---- totals for the footer and the cap notice ----
  const chosen = sections.filter((s) => choice.sections[s.key]?.on && pickedFields(s, choice).length > 0)
  const counts = useMemo(() => {
    if (!data.data) return {}
    try {
      return sectionCounts(spec, data.data, appliedFilters, rights)
    } catch {
      return {}
    }
  }, [spec, data.data, appliedFilters, rights])
  const totalRows = chosen.reduce((n, s) => n + (counts[s.key]?.printed ?? 0), 0)
  // Cut: more rows than the file takes, or (paged lists) more on the server than were loaded.
  const capped = chosen.filter((s) => (counts[s.key]?.total ?? 0) > (counts[s.key]?.printed ?? 0))
  const previewCut = chosen.some((s) => (counts[s.key]?.rows ?? 0) > PREVIEW_ROWS)
  const filtersPending = JSON.stringify(filters) !== JSON.stringify(appliedFilters) || data.isFetching
  const buildError = previewDoc.error
  const canSave = !!data.data && chosen.length > 0 && !saving && !filtersPending && !buildError

  async function save() {
    const m = maker.current
    if (!data.data || !m) return
    let built: BuiltDocument
    try {
      built = buildDocument(spec, data.data, choice, appliedFilters, rights, {
        title,
        subtitle,
        note,
        firm: info.data?.firm_name,
        generatedBy,
        generatedAt: Date.now(),
        filters: summary,
        rowLimit: ROW_CAP,
      })
    } catch (e) {
      toast.error(`The PDF could not be made: ${errorText(e)}`)
      return
    }
    setSaving({ pct: 0 })
    m.dropQueued()
    try {
      // A save is never dropped for a newer preview (only previews are replaced).
      const r = await m.render(built.doc, (pct) => setSaving({ pct }), 'save')
      saveFile(r.bytes, fileName)
      toast.success(`Saved ${fileName}: ${r.pages} ${r.pages === 1 ? 'page' : 'pages'}, ${formatNumber(built.rows)} rows`)
      // The audit entry: who exported which page, sections and how many rows (never the data itself). Best effort.
      exportApi
        .log({
          page: spec.page,
          title: built.doc.title,
          note: built.doc.note,
          sections: built.sectionKeys,
          rows: built.rows,
          device_id: spec.page === 'device' && params.id != null ? Number(params.id) : null,
        })
        .catch(() => undefined)
      onClose()
    } catch (e) {
      // Closing the dialog cancels the build on purpose; any other failure is said.
      if (!mounted.current) return
      toast.error(`The PDF could not be built: ${errorText(e)}`)
      setSaving(null)
    }
  }

  const pagesShown = shownPages ?? preview?.pages ?? null
  const sameAsPage = JSON.stringify(filters) === JSON.stringify(pageFilters)
  return (
    <>
      <DialogHead
        title="Export to PDF"
        subtitle={
          <>
            {spec.title}: pick what goes into the file. It is saved as <span className="font-mono text-xs">{fileName}</span>.
          </>
        }
      />
      {/* Phones and narrow windows: options and preview are two tabs. */}
      <div className="flex gap-1 border-b border-border px-3 py-2 lg:hidden" role="tablist" aria-label="Export">
        {TABS.map((t) => (
          <button
            key={t}
            id={`export-tab-${t}`}
            type="button"
            role="tab"
            aria-selected={tab === t}
            aria-controls={`export-panel-${t}`}
            tabIndex={tab === t ? 0 : -1}
            onClick={() => setTab(t)}
            onKeyDown={(e) => arrowKeys(e, TABS, tab, setTab, 'export-tab')}
            className={cn(
              'inline-flex h-8 flex-1 items-center justify-center gap-1.5 rounded-md text-sm font-medium transition-colors duration-[120ms] [&_svg]:size-4',
              tab === t ? 'bg-surface-3 text-text' : 'text-muted hover:bg-surface-2 hover:text-text',
            )}
          >
            {t === 'options' ? <SlidersHorizontal aria-hidden /> : <Eye aria-hidden />}
            {t === 'options' ? 'Options' : 'Preview'}
          </button>
        ))}
      </div>
      <div className="grid min-h-0 flex-1 lg:grid-cols-[minmax(340px,400px)_1fr]">
        {/* ---- options ---- */}
        <div
          id="export-panel-options"
          role="tabpanel"
          aria-labelledby="export-tab-options"
          className={cn('min-h-0 overflow-y-auto border-border px-5 py-4 lg:block lg:border-r', tab === 'options' ? 'block' : 'hidden')}
        >
          {/* Locked while the file is built, so the file is exactly what was picked. */}
          <fieldset disabled={!!saving} className="m-0 flex min-w-0 flex-col gap-5 border-0 p-0 disabled:opacity-70">
            <LabeledField label="Title" htmlFor="export-title">
              <Input id="export-title" value={title} maxLength={120} onChange={(e) => setTitleEdit(e.target.value)} />
            </LabeledField>

            <section aria-labelledby="export-sections">
              <div className="mb-2 flex items-center justify-between gap-2">
                <h3 id="export-sections" className="text-sm font-semibold">
                  Sections
                </h3>
                {sections.length > 1 ? (
                  <span className="flex gap-1 text-xs">
                    <LinkButton onClick={() => setChoice(sections.reduce((c, s) => setSectionOn(c, s.key, true), choice))}>All</LinkButton>
                    <span className="text-subtle" aria-hidden>
                      ·
                    </span>
                    <LinkButton onClick={() => setChoice(sections.reduce((c, s) => setSectionOn(c, s.key, false), choice))}>None</LinkButton>
                  </span>
                ) : null}
              </div>
              {!data.data && data.isLoading ? (
                <div className="flex flex-col gap-2">
                  <Skeleton className="h-12 w-full" />
                  <Skeleton className="h-12 w-full" />
                </div>
              ) : sections.length === 0 ? (
                <p className="text-sm text-muted">Nothing on this page can be exported with your rights.</p>
              ) : (
                <ul className="flex flex-col gap-2">
                  {sections.map((s) => (
                    <SectionChooser key={s.key} section={s} choice={choice} count={counts[s.key]} onChange={setChoice} single={sections.length === 1} />
                  ))}
                </ul>
              )}
            </section>

            {spec.filters?.length ? (
              <section aria-labelledby="export-filters">
                <div className="mb-2 flex items-center justify-between gap-2">
                  <h3 id="export-filters" className="text-sm font-semibold">
                    Filters
                  </h3>
                  {sameAsPage ? (
                    <span className="text-xs text-subtle">Same as the page</span>
                  ) : (
                    <LinkButton onClick={() => setFilters(pageFilters)}>
                      <RotateCcw className="size-3.5" aria-hidden /> Back to the page's filters
                    </LinkButton>
                  )}
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-1 xl:grid-cols-2">
                  {spec.filters.map((f) => (
                    <FilterInput
                      key={f.key}
                      filter={f}
                      value={filters[f.key] ?? ''}
                      branchValue={filters[(spec.filters ?? []).find((x) => x.type === 'branch')?.key ?? ''] ?? ''}
                      tree={tree.data}
                      extra={loadedOptions[f.key]}
                      onChange={(v) => setFilters((cur) => ({ ...cur, [f.key]: v }))}
                    />
                  ))}
                </div>
              </section>
            ) : null}

            <section aria-labelledby="export-page">
              <h3 id="export-page" className="mb-2 text-sm font-semibold">
                Page (A4)
              </h3>
              <div className="grid grid-cols-2 gap-2" role="radiogroup" aria-labelledby="export-page">
                {ORIENTATIONS.map((o) => (
                  <button
                    key={o}
                    id={`export-orientation-${o}`}
                    type="button"
                    role="radio"
                    aria-checked={choice.orientation === o}
                    tabIndex={choice.orientation === o ? 0 : -1}
                    onClick={() => setChoice({ ...choice, orientation: o })}
                    onKeyDown={(e) => arrowKeys(e, ORIENTATIONS, choice.orientation, (v) => setChoice({ ...choice, orientation: v }), 'export-orientation')}
                    className={cn(
                      'flex h-10 items-center justify-center gap-2 rounded-md border text-sm transition-colors duration-[120ms] [&_svg]:size-4',
                      choice.orientation === o
                        ? 'border-primary bg-info-soft font-medium text-text shadow-[inset_0_0_0_1px_var(--primary)]'
                        : 'border-border-strong text-muted hover:bg-surface-2 hover:text-text',
                    )}
                  >
                    {o === 'portrait' ? <RectangleVertical aria-hidden /> : <RectangleHorizontal aria-hidden />}
                    {o === 'portrait' ? 'Portrait' : 'Landscape'}
                  </button>
                ))}
              </div>
              <p className="mt-1.5 text-xs text-subtle">Landscape fits wide tables with many columns.</p>
            </section>

            <LabeledField label="Note (optional)" htmlFor="export-note" help="Printed on the first page, e.g. why this report was made.">
              <textarea
                id="export-note"
                value={note}
                maxLength={500}
                rows={3}
                onChange={(e) => setNote(e.target.value)}
                className="w-full resize-y rounded-md border border-border-strong bg-surface px-2.5 py-1.5 text-base text-text placeholder:text-subtle hover:border-muted focus-visible:border-ring dark:bg-surface-2"
                placeholder="For the monthly IT review"
              />
            </LabeledField>
          </fieldset>
        </div>

        {/* ---- preview ---- */}
        <div
          id="export-panel-preview"
          role="tabpanel"
          aria-labelledby="export-tab-preview"
          className={cn('min-h-0 flex-col bg-surface-2 lg:flex', tab === 'preview' ? 'flex' : 'hidden')}
        >
          <div className="flex min-h-10 flex-wrap items-center gap-x-3 gap-y-1 border-b border-border bg-surface px-4 py-2 text-sm">
            <span className="font-medium">Preview</span>
            <span className="text-muted" data-testid="export-page-count">
              {/* A cut preview has fewer pages than the file: it says so. */}
              {pagesShown ? `${pagesShown} ${previewCut ? 'preview ' : ''}${pagesShown === 1 ? 'page' : 'pages'}` : null}
            </span>
            {data.isFetching || previewBusy ? (
              <span className="inline-flex items-center gap-1.5 text-xs text-subtle" role="status">
                <Loader2 className="size-3.5 animate-spin" aria-hidden />
                {loading ?? (data.isFetching ? 'Loading data…' : 'Updating…')}
              </span>
            ) : null}
            {previewCut ? <span className="ml-auto text-xs text-subtle">Tables show their first {PREVIEW_ROWS} rows here; the file has them all.</span> : null}
          </div>
          {/* Focusable, so the pages can be scrolled with the keyboard too. */}
          <div className="min-h-0 flex-1 overflow-y-auto p-4 focus-visible:outline-2 focus-visible:outline-ring sm:p-6" tabIndex={0} role="region" aria-label="PDF preview">
            {data.isError && !data.data ? (
              <ErrorState error={data.error} onRetry={() => void data.refetch()} />
            ) : buildError ? (
              <ErrorState error={new Error(`The export could not be made: ${buildError}`)} />
            ) : previewError ? (
              <ErrorState error={new Error(previewError)} />
            ) : chosen.length === 0 && data.data ? (
              <p className="py-16 text-center text-sm text-muted">Pick at least one section with at least one field.</p>
            ) : (
              <PdfPreview bytes={preview?.bytes ?? null} landscape={choice.orientation === 'landscape'} onPages={setShownPages} />
            )}
          </div>
        </div>
      </div>

      {/* ---- footer ---- */}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-border px-5 py-3">
        <div className="min-w-0 flex-[1_1_16rem] text-sm text-muted" aria-live="polite">
          {saving ? (
            <span className="flex items-center gap-3">
              <span className="whitespace-nowrap">
                {saving.pct > 0 ? `Building the PDF… ${Math.round(saving.pct * 100)}%` : 'Laying out the pages…'}
              </span>
              <span className="h-1.5 w-40 overflow-hidden rounded-full bg-surface-3" aria-hidden>
                <span className="block h-full rounded-full bg-primary transition-[width] duration-200" style={{ width: `${Math.max(4, saving.pct * 100)}%` }} />
              </span>
            </span>
          ) : capped.length ? (
            <span className="flex items-start gap-1.5 text-warn" data-testid="export-cap-warning">
              <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
              <span>
                {capped.map((s) => `${s.title}: ${formatNumber(counts[s.key].printed)} of ${formatNumber(counts[s.key].total)} rows`).join('; ')} go
                into the file. Narrow the filters to export the rest.
              </span>
            </span>
          ) : data.data ? (
            <span data-testid="export-summary">
              {chosen.length} {chosen.length === 1 ? 'section' : 'sections'} · {formatNumber(totalRows)} {totalRows === 1 ? 'row' : 'rows'}
              {preview?.pages && !previewCut ? ` · ${preview.pages} ${preview.pages === 1 ? 'page' : 'pages'}` : ''}
            </span>
          ) : null}
        </div>
        <div className="ml-auto flex gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" icon={<Download />} loading={!!saving} disabled={!canSave} onClick={() => void save()} data-testid="export-download">
            Download PDF
          </Button>
        </div>
      </div>
    </>
  )
}

function LinkButton({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" onClick={onClick} className="inline-flex items-center gap-1 text-xs font-medium text-link hover:underline disabled:opacity-60">
      {children}
    </button>
  )
}

function LabeledField({ label, htmlFor, help, children }: { label: string; htmlFor: string; help?: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={htmlFor} className="text-sm font-semibold">
        {label}
      </label>
      {children}
      {help ? <p className="text-xs text-subtle">{help}</p> : null}
    </div>
  )
}

/** One section: tick it, see its row count, open it to pick its fields (all / none). */
function SectionChooser<D>({
  section,
  choice,
  count,
  onChange,
  single,
}: {
  section: ExportSection<D>
  choice: ExportChoice
  count: { rows: number; total: number; printed: number } | undefined
  onChange: (c: ExportChoice) => void
  single: boolean
}) {
  const on = !!choice.sections[section.key]?.on
  const picked = pickedFields(section, choice).length
  const [open, setOpen] = useState(single)
  const fieldsId = `export-fields-${section.key}`
  return (
    <li className={cn('rounded-md border transition-colors duration-[120ms]', on ? 'border-border-strong bg-surface' : 'border-border bg-surface-2/40')} data-testid={`export-section-${section.key}`}>
      <div className="flex items-start gap-2 px-3 py-2.5">
        <div className="min-w-0 flex-1">
          <Checkbox
            checked={on}
            onCheckedChange={(v) => onChange(setSectionOn(choice, section.key, v))}
            label={
              <span className="flex flex-wrap items-baseline gap-x-2">
                <span className="font-medium">{section.title}</span>
                {count ? (
                  <span className={cn('text-xs font-normal', count.total > count.printed ? 'text-warn' : 'text-subtle')}>
                    {count.total > count.printed
                      ? `${formatNumber(count.printed)} of ${formatNumber(count.total)} rows`
                      : `${formatNumber(count.rows)} ${count.rows === 1 ? 'row' : 'rows'}`}
                  </span>
                ) : null}
              </span>
            }
            description={section.description}
          />
        </div>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={fieldsId}
          onClick={() => setOpen(!open)}
          className="inline-flex h-7 shrink-0 items-center gap-1 rounded-md px-2 text-xs text-muted hover:bg-surface-2 hover:text-text"
        >
          <span className="tabular-nums">
            {picked}/{section.fields.length}
          </span>
          <span>{section.kind === 'details' ? 'details' : 'columns'}</span>
          <ChevronDown className={cn('size-3.5 transition-transform duration-150', open && 'rotate-180')} aria-hidden />
        </button>
      </div>
      {open ? (
        <div id={fieldsId} className={cn('border-t border-border px-3 pb-3 pt-2', !on && 'opacity-60')}>
          <div className="mb-2 flex items-center gap-1 text-xs">
            <LinkButton onClick={() => onChange(setAllFields(setSectionOn(choice, section.key, true), section, true))}>All</LinkButton>
            <span className="text-subtle" aria-hidden>
              ·
            </span>
            <LinkButton onClick={() => onChange(setAllFields(choice, section, false))}>None</LinkButton>
          </div>
          <div className="grid grid-cols-1 gap-x-3 gap-y-1.5 sm:grid-cols-2">
            {section.fields.map((f) => (
              <Checkbox
                key={f.key}
                checked={(choice.sections[section.key]?.fields ?? []).includes(f.key)}
                onCheckedChange={(v) => {
                  const next = setField(choice, section.key, f.key, v)
                  // Ticking a field of an unticked section turns the section on.
                  onChange(v && !on ? setSectionOn(next, section.key, true) : next)
                }}
                label={<span className="text-sm">{f.label}</span>}
              />
            ))}
          </div>
          {on && picked === 0 ? <p className="mt-2 text-xs text-warn">No fields picked: this section is left out.</p> : null}
        </div>
      ) : null}
    </li>
  )
}

/** The options of a select, branch or room filter, and its "everything" label. */
function selectOptions(
  filter: ExportFilter,
  tree: Branch[] | undefined,
  branchValue: string,
  extra: ExportFilterOption[] | undefined,
): { options: ExportFilterOption[]; all: string } {
  if (filter.type === 'select') return { options: [...filter.options, ...(extra ?? [])], all: filter.allLabel ?? 'All' }
  if (filter.type === 'branch') return { options: (tree ?? []).map((b) => ({ value: String(b.id), label: b.name })), all: 'All branches' }
  const branches = (tree ?? []).filter((b) => !branchValue || String(b.id) === branchValue)
  return {
    options: branches.flatMap((b) => b.rooms.map((r) => ({ value: String(r.id), label: branchValue ? r.name : `${b.name} › ${r.name}` }))),
    all: 'All rooms',
  }
}

function FilterInput({
  filter,
  value,
  branchValue,
  tree,
  extra,
  onChange,
}: {
  filter: ExportFilter
  value: string
  branchValue: string
  tree: Branch[] | undefined
  extra: ExportFilterOption[] | undefined
  onChange: (v: string) => void
}) {
  const id = `export-filter-${filter.key}`
  const label = (
    <label htmlFor={id} className="text-xs font-medium text-muted">
      {filter.label}
    </label>
  )
  let control: ReactNode
  if (filter.type === 'text') {
    control = <Input id={id} value={value} placeholder={filter.placeholder} onChange={(e) => onChange(e.target.value)} />
  } else if (filter.type === 'date') {
    control = <Input id={id} type="date" value={value} onChange={(e) => onChange(e.target.value)} />
  } else {
    const { options: listed, all } = selectOptions(filter, tree, branchValue, extra)
    // A value the list doesn't have (yet): keep it selectable, so the page's filter is never dropped silently.
    const options = value && !listed.some((o) => o.value === value) ? [...listed, { value, label: `#${value}` }] : listed
    control = (
      <NativeSelect id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{all}</option>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </NativeSelect>
    )
  }
  return (
    <div className="flex min-w-0 flex-col gap-1">
      {label}
      {control}
    </div>
  )
}
