// PDF export (T9): what a page offers for export, what the admin picks, and the plain document that becomes the PDF.
// A page describes its export once (lib/export/specs/<page>.ts): sections, the fields (columns) of each, filters and
// how to load the data. The Export dialog (components/export) shows the choices; model.ts turns the choice and the
// data into an ExportDocument (plain JSON), and pdf-definition.ts turns that into the PDF in a worker.
import type { Permission } from '@/lib/types'
import type { StatusKind } from '@/lib/status'

/** A status cell: its word carries the meaning (readable in black and white); the colour is only an extra. */
export interface ExportStatus {
  status: StatusKind
  text: string
}

/** One value of an exported cell. null / undefined / '' print as a dash, never as 0. */
export type ExportValue = string | number | boolean | null | undefined | ExportStatus

export interface ExportField<R> {
  key: string
  label: string
  value: (row: R) => ExportValue
  /** Not picked until the admin ticks it (rarely needed columns). */
  optional?: boolean
  align?: 'left' | 'right'
  /** Addresses, versions, ids: printed a little smaller so long values fit. */
  mono?: boolean
  /** Share of the table width: narrow (numbers, status), wide (names, paths, notes). */
  width?: 'narrow' | 'normal' | 'wide'
  /** Keeps the value's line breaks (script text, job output, notes). */
  multiline?: boolean
}

/** What the user may see: the same checks as the pages (useAuth's can / isSuperAdmin). */
export interface Rights {
  can: (p: Permission) => boolean
  isSuperAdmin: boolean
}

/** The page's current filter values (strings; '' = no filter). */
export type FilterValues = Record<string, string>

/** What the page passes to its Export button: its context (a device id) and its current filters. */
export type PageParams = Record<string, string | number | boolean | null | undefined>

export interface ExportSection<D, R = unknown> {
  key: string
  title: string
  /** table: one row per item; details: one item shown as label / value pairs (the fields are the labels). */
  kind?: 'table' | 'details'
  /** One line under the section name in the dialog. */
  description?: string
  /** Not picked until the admin ticks it. */
  optional?: boolean
  /** Shown only to users with this right (any one of a list). Super admins see everything. */
  perm?: Permission | Permission[]
  superOnly?: boolean
  /** Hidden when it does not apply to the loaded data (e.g. Users on a printer). */
  when?: (data: D) => boolean
  rows: (data: D, filters: FilterValues) => R[]
  fields: ExportField<R>[]
  /** A short line printed under the heading, e.g. "Newest 500 of 1,204 events". */
  note?: (data: D, filters: FilterValues) => string | null | undefined
  /**
   * How many rows the server has when the loader fetched only part of them (a paged list cut at its cap): the dialog
   * warns and the PDF says how many are left out. Omit when `rows` is everything.
   */
  total?: (data: D, filters: FilterValues) => number | null | undefined
  /** Printed when there are no rows. */
  empty?: string
}

export interface ExportFilterOption {
  value: string
  label: string
}

interface FilterBase {
  key: string
  label: string
  /** The value when the page passes none ('' = no filter). */
  default?: string
}

export type ExportFilter =
  | (FilterBase & {
      type: 'select'
      options: ExportFilterOption[]
      /** More options from the server (e.g. the device categories), added after `options`. */
      loadOptions?: () => Promise<ExportFilterOption[]>
      allLabel?: string
    })
  | (FilterBase & { type: 'text'; placeholder?: string })
  /** yyyy-mm-dd, a day in India time. */
  | (FilterBase & { type: 'date' })
  /** Branch / room from the location tree (the room list follows the branch filter when there is one). */
  | (FilterBase & { type: 'branch' })
  | (FilterBase & { type: 'room' })

export interface LoadContext {
  params: PageParams
  filters: FilterValues
  signal: AbortSignal
  /** Progress text while loading many pages of rows ("Loading events: 1,500 of 4,210"). */
  progress: (text: string) => void
  /** The user's rights: skip calls for sections the user can't export (they would only answer 403). */
  rights: Rights
}

export interface ExportSpec<D = unknown> {
  /** File name and storage key: Orbit-<page>-<date>.pdf. Lower case, dashes. */
  page: string
  /** The default title on the PDF. */
  title: string
  /** A title made from the loaded data (the device page: its name). */
  titleFrom?: (data: D, params: PageParams) => string
  /** A line under the title (the device page: type, branch and room). */
  subtitleFrom?: (data: D, params: PageParams) => string | null | undefined
  /** A name for the file after the page: Orbit-device-<this>-<date>.pdf (made safe for file names). */
  fileNameFrom?: (data: D, params: PageParams) => string | null | undefined
  filters?: ExportFilter[]
  load: (ctx: LoadContext) => Promise<D>
  // Each section has its own row type: the spec helpers (section(), table()) check each one; here they are mixed.
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  sections: ExportSection<D, any>[]
}

// ---- What the admin picked (remembered per page in this browser) ----

export type Orientation = 'portrait' | 'landscape'

export interface SectionChoice {
  on: boolean
  /** Picked field keys (printed in the spec's order). */
  fields: string[]
}

export interface ExportChoice {
  sections: Record<string, SectionChoice>
  orientation: Orientation
}

// ---- The document: plain data, so it can go to the PDF worker ----

/** A printed cell: text, or a status as [text, kind]. */
export type DocCell = string | { t: string; s: StatusKind }

export interface DocColumn {
  label: string
  align: 'left' | 'right'
  mono: boolean
  width: 'narrow' | 'normal' | 'wide'
  /** Keeps line breaks and indentation. */
  multiline?: boolean
}

export type DocSection =
  | {
      kind: 'table'
      title: string
      note: string | null
      columns: DocColumn[]
      rows: DocCell[][]
      /** Rows before the cap. */
      total: number
      empty: string
    }
  | {
      kind: 'details'
      title: string
      note: string | null
      pairs: { label: string; value: DocCell; mono: boolean; multiline?: boolean }[]
      empty: string
    }

export interface ExportDocument {
  title: string
  subtitle: string | null
  /** The firm's name from Reports settings, above the title ("" = none). */
  firm: string
  generatedBy: string
  /** "13 Oct 2026, 17:05 IST" */
  generatedAt: string
  filters: { label: string; value: string }[]
  note: string
  orientation: Orientation
  sections: DocSection[]
  /** Rows left out by the row cap or the preview (0 = none); printed as a notice. */
  rowsLeftOut: number
  /** Preview only: tables cut to the first rows so it stays quick. */
  preview: boolean
}
