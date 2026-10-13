// The pdfmake document definition for an ExportDocument: the Orbit look on paper. Pure (no pdfmake import), so the
// layout rules are unit tested; the worker (pdf-render.ts) turns it into the PDF file.
import { DASH } from '@/lib/format'
import type { StatusKind } from '@/lib/status'
import type { DocCell, DocColumn, DocSection, ExportDocument, Orientation } from './types'

// pdfmake's definition is plain objects, with functions for headers, footers and table layouts.
export type PdfNode = Record<string, unknown> | string | PdfNode[]
export interface PdfDefinition {
  pageSize: string
  pageOrientation: Orientation
  pageMargins: [number, number, number, number]
  info: Record<string, string>
  defaultStyle: Record<string, unknown>
  styles: Record<string, Record<string, unknown>>
  header: (currentPage: number, pageCount: number) => PdfNode | null
  footer: (currentPage: number, pageCount: number) => PdfNode
  content: PdfNode[]
  pageBreakBefore: typeof keepHeadingWithTable
}

// Light-theme tokens (styles/tokens.css): paper is always light. Status text colours stay dark enough to read in
// black and white, and every status also has its word, so colour is never the only signal.
export const PDF_COLORS = {
  text: '#0f172a',
  muted: '#475569',
  subtle: '#5b6a7e',
  border: '#e2e6ec',
  borderStrong: '#c7cfda',
  head: '#eef1f5',
  zebra: '#f6f7f9',
  primary: '#2563eb',
  noteBg: '#eef4ff',
  warnBg: '#fff7e6',
} as const

export const STATUS_TEXT: Record<StatusKind, string> = {
  ok: '#166534',
  warn: '#92400e',
  crit: '#b91c1c',
  info: '#1d4ed8',
  unknown: '#475569',
}
export const STATUS_DOT: Record<StatusKind, string> = {
  ok: '#16a34a',
  warn: '#d97706',
  crit: '#dc2626',
  info: '#2563eb',
  unknown: '#7c8ba0',
}

/** The Orbit mark (components/layout/app-shell.tsx), with the primary colour written out. */
export const ORBIT_MARK_SVG =
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="7" fill="#2563eb"/>' +
  '<circle cx="16" cy="16" r="5" fill="#ffffff"/><ellipse cx="16" cy="16" rx="11" ry="5.5" fill="none" stroke="#ffffff" ' +
  'stroke-width="1.8" transform="rotate(-30 16 16)"/></svg>'

export const CONFIDENTIAL = 'Confidential – internal use'

const PAGE = { portrait: { w: 595.28, h: 841.89 }, landscape: { w: 841.89, h: 595.28 } } as const
export const MARGIN_X = 40
const MARGIN_TOP = 50
const MARGIN_BOTTOM = 44
const CELL_PAD_X = 4
const CELL_PAD_Y = 2.6
const DOT = '·'

// ---- Text and fonts ----
// Roboto prints Latin, Greek and Cyrillic; Noto Sans Devanagari prints Hindi (names typed in Orbit Setup, notes, the
// firm's name). Each string is cut into runs per script and every Devanagari run gets the Noto font. A character
// neither font has prints as "?" (never an empty box).

export const NOTO_DEVANAGARI = 'NotoDeva'

/** Code points (ranges) Roboto Regular, Medium and Italic all have: measured with fontkit, checked in export.test.ts. */
export const ROBOTO_RANGES: readonly [number, number][] = [
  [0x20, 0x7e], [0xa0, 0x17f], [0x18f, 0x18f], [0x192, 0x192], [0x1a0, 0x1a1], [0x1af, 0x1b0], [0x1f0, 0x1f0],
  [0x1fa, 0x1ff], [0x218, 0x21b], [0x237, 0x237], [0x259, 0x259], [0x2bc, 0x2bc], [0x2c6, 0x2c7], [0x2c9, 0x2c9],
  [0x2d8, 0x2dd], [0x2f3, 0x2f3], [0x300, 0x301], [0x303, 0x303], [0x309, 0x309], [0x30f, 0x30f], [0x323, 0x323],
  [0x384, 0x38a], [0x38c, 0x38c], [0x38e, 0x3a1], [0x3a3, 0x3ce], [0x3d1, 0x3d2], [0x3d6, 0x3d6], [0x400, 0x486],
  [0x488, 0x513], [0x1e00, 0x1e01], [0x1e3e, 0x1e3f], [0x1e80, 0x1e85], [0x1e9e, 0x1e9e], [0x1ea0, 0x1ef9],
  [0x1f4d, 0x1f4d], [0x2000, 0x200b], [0x2010, 0x2011], [0x2013, 0x2015], [0x2017, 0x201e], [0x2020, 0x2022],
  [0x2025, 0x2027], [0x2030, 0x2030], [0x2032, 0x2033], [0x2039, 0x203a], [0x203c, 0x203c], [0x2044, 0x2044],
  [0x2070, 0x2070], [0x2074, 0x208e], [0x20a3, 0x20a4], [0x20a6, 0x20ac], [0x20b1, 0x20b1], [0x20b9, 0x20ba],
  [0x20bc, 0x20bd], [0x20c1, 0x20c1], [0x2105, 0x2105], [0x2113, 0x2113], [0x2116, 0x2116], [0x2122, 0x2122],
  [0x2126, 0x2126], [0x212e, 0x212e], [0x215b, 0x215e], [0x2202, 0x2202], [0x2206, 0x2206], [0x220f, 0x220f],
  [0x2211, 0x2212], [0x221a, 0x221a], [0x221e, 0x221e], [0x222b, 0x222b], [0x2248, 0x2248], [0x2260, 0x2260],
  [0x2264, 0x2265], [0x25a0, 0x25a0], [0x25ca, 0x25cb], [0x25cf, 0x25cf], [0xfb01, 0xfb04], [0xfffd, 0xfffd],
]

export function robotoHas(cp: number): boolean {
  let lo = 0
  let hi = ROBOTO_RANGES.length - 1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    const [a, b] = ROBOTO_RANGES[mid]
    if (cp < a) hi = mid - 1
    else if (cp > b) lo = mid + 1
    else return true
  }
  return false
}

/** Devanagari, Vedic extensions, Devanagari extended, and the joiners that shape conjuncts. */
export function isDevanagari(cp: number): boolean {
  return (cp >= 0x900 && cp <= 0x97f) || (cp >= 0x1cd0 && cp <= 0x1cff) || (cp >= 0xa8e0 && cp <= 0xa8ff) || cp === 0x200c || cp === 0x200d
}

const ch = (cp: number) => String.fromCodePoint(cp)
const ZWSP = ch(0x200b)

/** Characters the fonts have no glyph for, written with ones they have. */
const REPLACE: [string, string][] = [
  [ch(0x2192), ch(0x203a)], // right arrow as a single right-pointing angle quote
  [ch(0x2190), ch(0x2039)], // left arrow
  [ch(0x21d2), ch(0x203a)], // double right arrow
  [ch(0x2193), 'down '],
  [ch(0x2191), 'up '],
  [ch(0x202f), ' '], // narrow no-break space
  [ch(0x2007), ' '], // figure space
  [ch(0x2713), 'Yes'], // check marks
  [ch(0x2714), 'Yes'],
  [ch(0x2715), 'No'], // crosses
  [ch(0x2717), 'No'],
  [ch(0x2718), 'No'],
  [ch(0x00ad), ''], // soft hyphen
  [ch(0xfeff), ''], // byte order mark
]

/** Break points inside long unbroken values (paths, keys, MAC lists), so a cell wraps instead of running over. */
function breakLong(s: string): string {
  return s.replace(/\S{18,}/g, (tok) => {
    // Break after separators, then every 12 characters of a long run without one.
    const soft = tok.replace(/([\\/._\-:,;=&?@|+])/g, `$1${ZWSP}`)
    return soft
      .split(ZWSP)
      .map((part) => (part.length > 14 ? part.replace(/(.{12})/g, `$1${ZWSP}`) : part))
      .join(ZWSP)
  })
}

/** The string cut into runs per font: Devanagari runs for Noto, the rest for Roboto (unknown characters as "?"). */
export function fontRuns(s: string): { text: string; deva: boolean }[] {
  let text = s
  for (const [from, to] of REPLACE) if (text.includes(from)) text = text.split(from).join(to)
  const runs: { text: string; deva: boolean }[] = []
  for (const c of text) {
    const cp = c.codePointAt(0) ?? 0
    const deva = isDevanagari(cp)
    const out = deva || cp === 10 || robotoHas(cp) ? c : cp < 0x20 ? ' ' : '?'
    const last = runs[runs.length - 1]
    if (last && last.deva === deva) last.text += out
    else runs.push({ text: out, deva })
  }
  return runs
}

/** Text for the PDF as one plain string (measuring and tests): the font fixes and the wrap points. */
export function pdfText(s: string): string {
  return fontRuns(s)
    .map((r) => (r.deva ? r.text : breakLong(r.text)))
    .join('')
}

/** Text for a pdfmake text node: a string, or runs with the Devanagari font where needed. */
export function pdfInline(s: string): string | { text: string; font?: string }[] {
  const runs = fontRuns(s)
  if (runs.length === 0) return ''
  if (runs.length === 1 && !runs[0].deva) return breakLong(runs[0].text)
  return runs.map((r) => (r.deva ? { text: r.text, font: NOTO_DEVANAGARI } : { text: breakLong(r.text) }))
}

function cellText(c: DocCell): string {
  return typeof c === 'string' ? c : c.t
}

/** Characters of the longest line (a multi-line cell is as wide as its widest line). */
function cellLen(c: DocCell): number {
  const t = cellText(c)
  const longest = t.includes('\n') ? Math.max(...t.split('\n').map((l) => l.length)) : t.length
  return longest + (typeof c === 'string' ? 0 : 2)
}

function longestWord(s: string): number {
  return Math.max(1, ...s.split(/\s+/).map((w) => w.length))
}

/** Lines a text takes in a column of `width` points at `fontSize` (a generous guess: ~0.55 em per character). */
export function estimateLines(text: string, width: number, fontSize: number): number {
  const perLine = Math.max(1, Math.floor(width / (fontSize * 0.55)))
  return text.split('\n').reduce((n, line) => n + Math.max(1, Math.ceil(line.length / perLine)), 0)
}

/** The height a table may use on one page below its header row (points). */
export function usableHeight(orientation: Orientation): number {
  return PAGE[orientation].h - MARGIN_TOP - MARGIN_BOTTOM - 30
}

/** Line height of the document's text (Roboto's line box at lineHeight 1.15). */
const linePt = (fontSize: number) => fontSize * 1.38

/**
 * True when a row may be taller than about half a page: such a table lets its rows continue on the next page
 * (pdfmake can't place an unbreakable row taller than a page and would leave it out). Short rows stay whole.
 */
export function needsRowBreaks(rows: DocCell[][], widths: number[], fontSize: number, orientation: Orientation): boolean {
  const limit = usableHeight(orientation) * 0.5
  return rows.some((r) => Math.max(...r.map((c, i) => estimateLines(cellText(c), widths[i] ?? 100, fontSize))) * linePt(fontSize) + 2 * CELL_PAD_Y > limit)
}

const WIDTH_FACTOR = { narrow: 0.75, normal: 1, wide: 1.45 } as const

export interface TableLayout {
  fontSize: number
  widths: number[]
}

/** The width tables can use on a page (points). */
export function contentWidth(orientation: Orientation): number {
  return PAGE[orientation].w - 2 * MARGIN_X
}

/**
 * Column widths (points, without the cell padding) and the font size for a table: sized to the content (the 90th
 * percentile length of each column, so one long value does not take the page), never narrower than the longest word
 * of the header, and always exactly the page width.
 */
export function tableLayout(columns: DocColumn[], rows: DocCell[][], orientation: Orientation): TableLayout {
  const n = columns.length
  const available = contentWidth(orientation) - n * 2 * CELL_PAD_X
  const step = Math.max(1, Math.ceil(rows.length / 400))
  const sample = step > 1 ? rows.filter((_, i) => i % step === 0) : rows
  const p90 = (xs: number[]) => {
    const s = [...xs].sort((a, b) => a - b)
    return s.length ? s[Math.min(s.length - 1, Math.floor(s.length * 0.9))] : 0
  }
  // Words (a user name, a status, "13 Oct 2026,") should not break in the middle: the longest word of the header and
  // the usual longest word of the cells, up to 16 characters.
  const minChars = columns.map((c, i) =>
    Math.min(16, Math.max(longestWord(c.label), p90(sample.map((r) => longestWord(cellText(r[i] ?? '')) + (typeof r[i] === 'string' ? 0 : 2))))),
  )
  const lens = columns.map((_, i) => p90(sample.map((r) => cellLen(r[i] ?? ''))))
  const want = columns.map((c, i) => Math.max(minChars[i], Math.min(Math.max(lens[i], 3), 46)) * WIDTH_FACTOR[c.width])
  const total = want.reduce((a, b) => a + b, 0) || 1
  // The font size at which each column's text fits on about one line (long values may wrap to a few), 6 to 9 pt;
  // ~0.52 em per character on average for Roboto.
  const fit = columns.map((c, i) => Math.max(minChars[i], Math.min(Math.max(lens[i], 3), 28)) * WIDTH_FACTOR[c.width])
  let fontSize = Math.round(Math.max(6, Math.min(9, available / (fit.reduce((a, b) => a + b, 0) * 0.52))) * 2) / 2
  const minFor = (fs: number) => minChars.map((k) => k * fs * 0.6 + 1)
  while (fontSize > 6 && minFor(fontSize).reduce((a, b) => a + b, 0) > available) fontSize -= 0.5
  let minW = minFor(fontSize)
  const minTotal = minW.reduce((a, b) => a + b, 0)
  if (minTotal > available) minW = minW.map((w) => (w * available) / minTotal)
  let widths = want.map((w) => (available * w) / total)
  // Lift columns below their minimum, take the room from the ones with the most to spare.
  for (let pass = 0; pass < 3; pass++) {
    let deficit = 0
    widths = widths.map((w, i) => {
      if (w < minW[i]) {
        deficit += minW[i] - w
        return minW[i]
      }
      return w
    })
    if (deficit <= 0.01) break
    const spare = widths.map((w, i) => Math.max(0, w - minW[i]))
    const spareTotal = spare.reduce((a, b) => a + b, 0)
    if (spareTotal <= 0) break
    widths = widths.map((w, i) => w - (deficit * spare[i]) / spareTotal)
  }
  return { fontSize, widths: widths.map((w) => Math.max(8, Math.floor(w * 100) / 100)) }
}

function textCell(c: DocCell, col: Pick<DocColumn, 'align' | 'mono' | 'multiline'>, fontSize: number): Record<string, unknown> {
  // Multi-line values (scripts, output) keep their indentation.
  const base = { alignment: col.align, fontSize: col.mono ? fontSize - 0.5 : fontSize, ...(col.multiline ? { preserveLeadingSpaces: true } : {}) }
  if (typeof c === 'string') {
    return c === DASH ? { ...base, text: DASH, color: PDF_COLORS.subtle } : { ...base, text: pdfInline(c) }
  }
  return {
    ...base,
    text: [
      { text: '● ', color: STATUS_DOT[c.s], fontSize: fontSize - 1.5 },
      { text: pdfInline(c.t), color: STATUS_TEXT[c.s], bold: c.s === 'crit' },
    ],
  }
}

type TableNode = { table: { body: unknown[] } }

const zebraLayout = {
  fillColor: (row: number) => (row === 0 ? PDF_COLORS.head : row % 2 === 0 ? PDF_COLORS.zebra : null),
  hLineWidth: (i: number, node: TableNode) => (i === 0 || i === 1 || i === node.table.body.length ? 0.6 : 0.3),
  hLineColor: (i: number) => (i <= 1 ? PDF_COLORS.borderStrong : PDF_COLORS.border),
  vLineWidth: () => 0,
  paddingLeft: () => CELL_PAD_X,
  paddingRight: () => CELL_PAD_X,
  paddingTop: () => CELL_PAD_Y,
  paddingBottom: () => CELL_PAD_Y,
}

const detailsLayout = {
  hLineWidth: (i: number, node: TableNode) => (i === 0 || i === node.table.body.length ? 0 : 0.3),
  hLineColor: () => PDF_COLORS.border,
  vLineWidth: () => 0,
  paddingLeft: (i: number) => (i % 2 === 0 ? 0 : CELL_PAD_X),
  paddingRight: () => CELL_PAD_X,
  paddingTop: () => 3,
  paddingBottom: () => 3,
}

function boxLayout(bar: string, fill: string) {
  return {
    hLineWidth: () => 0,
    vLineWidth: (i: number) => (i === 0 ? 2 : 0),
    vLineColor: () => bar,
    fillColor: () => fill,
    paddingLeft: () => 8,
    paddingRight: () => 8,
    paddingTop: () => 4,
    paddingBottom: () => 4,
  }
}

function fmt(n: number): string {
  return new Intl.NumberFormat('en-IN').format(n)
}

export function rowCountText(s: DocSection): string {
  if (s.kind !== 'table') return ''
  if (s.total > s.rows.length) return `${fmt(s.rows.length)} of ${fmt(s.total)} rows`
  return `${fmt(s.rows.length)} ${s.rows.length === 1 ? 'row' : 'rows'}`
}

function sectionHeading(s: DocSection, keepWithTable: boolean): PdfNode[] {
  const count = rowCountText(s)
  const out: PdfNode[] = [
    {
      text: [{ text: pdfInline(s.title), style: 'h2' }, ...(count ? [{ text: `    ${count}`, style: 'count' }] : [])],
      // Never alone at the bottom of a page: pageBreakBefore moves it to the page where its table starts.
      ...(keepWithTable ? { headlineLevel: 1 } : {}),
      margin: [0, 14, 0, 4],
    },
  ]
  if (s.note) out.push({ text: pdfInline(s.note), style: 'sectionNote', margin: [0, 0, 0, 4] })
  return out
}

/** pdfmake's page-break hook: a section heading whose table starts on a later page moves there with it. */
export function keepHeadingWithTable(
  node: { headlineLevel?: number },
  nodes: { getFollowingNodesOnPage: () => { table?: unknown }[] },
): boolean {
  if (node.headlineLevel !== 1) return false
  return !nodes.getFollowingNodesOnPage().some((n) => n.table !== undefined)
}

function tableSection(s: Extract<DocSection, { kind: 'table' }>, orientation: Orientation): PdfNode[] {
  if (s.rows.length === 0) return [...sectionHeading(s, false), { text: pdfInline(s.empty), style: 'empty' }]
  const { fontSize, widths } = tableLayout(s.columns, s.rows, orientation)
  const header = s.columns.map((c) => ({
    text: pdfInline(c.label),
    bold: true,
    fontSize: Math.max(6, fontSize - 0.5),
    color: PDF_COLORS.muted,
    alignment: c.align,
  }))
  const body = s.rows.map((r) => s.columns.map((c, i) => textCell(r[i] ?? DASH, c, fontSize)))
  // Rows stay whole, unless one is so tall (script text, job output) that it must continue on the next page: pdfmake
  // leaves out an unbreakable row (or header + first row kept together) taller than a page.
  const breakRows = needsRowBreaks(s.rows, widths, fontSize, orientation)
  return [
    ...sectionHeading(s, true),
    {
      // The header row repeats on every page.
      table: {
        headerRows: 1,
        keepWithHeaderRows: breakRows ? 0 : 1,
        dontBreakRows: !breakRows,
        widths,
        body: [header, ...body],
      },
      layout: zebraLayout,
      fontSize,
    },
  ]
}

function detailsSection(s: Extract<DocSection, { kind: 'details' }>, orientation: Orientation): PdfNode[] {
  if (s.pairs.length === 0) return [...sectionHeading(s, false), { text: pdfInline(s.empty), style: 'empty' }]
  type Pair = (typeof s.pairs)[number]
  const label = (p: Pair) => ({ text: pdfInline(p.label), color: PDF_COLORS.muted, fontSize: 8.5 })
  const value = (p: Pair) => textCell(p.value, { align: 'left', mono: p.mono, multiline: p.multiline }, 9)
  // Landscape: two pairs per line, so a short list doesn't leave half the page empty (not with long values).
  const width = contentWidth(orientation)
  const valueWidth2 = (width - 220) / 2
  const tall = (w: number) => needsRowBreaks(s.pairs.map((p) => [p.value]), [w], 9, orientation)
  const twoUp = orientation === 'landscape' && s.pairs.length > 4 && !s.pairs.some((p) => cellLen(p.value) > 120)
  const body: PdfNode[][] = []
  if (twoUp) {
    const half = Math.ceil(s.pairs.length / 2)
    for (let i = 0; i < half; i++) {
      const a = s.pairs[i]
      const b = s.pairs[i + half]
      body.push([label(a), value(a), b ? label(b) : '', b ? value(b) : ''])
    }
  } else {
    for (const p of s.pairs) body.push([label(p), value(p)])
  }
  const valueWidth = twoUp ? valueWidth2 : width - 150
  const table = {
    table: { dontBreakRows: !tall(valueWidth), widths: twoUp ? [110, '*', 110, '*'] : [150, '*'], body },
    layout: detailsLayout,
  }
  // A details block that fits on one page moves to the next page whole, heading included (it is never left at the
  // bottom of a page); a longer one flows, its heading kept with it by pageBreakBefore.
  const rows = twoUp ? Math.ceil(s.pairs.length / 2) : s.pairs.length
  const lines = s.pairs.reduce((n, p) => n + estimateLines(cellText(p.value), valueWidth, 9), 0)
  const height = (twoUp ? lines / 2 : lines) * linePt(9) + rows * 6 + 40 + (s.note ? 14 : 0)
  if (height < usableHeight(orientation) * 0.9) return [{ stack: [...sectionHeading(s, false), table], unbreakable: true }]
  return [...sectionHeading(s, true), table]
}

/** The first page's title block: the mark, the firm, the title, who and when, the filters and what is inside. */
function firstPage(doc: ExportDocument): PdfNode[] {
  const contents = doc.sections.length
    ? doc.sections.map((s) => (s.kind === 'table' ? `${s.title} (${fmt(s.total)})` : s.title)).join(`  ${DOT}  `)
    : 'No sections picked'
  const filters = doc.filters.length
    ? doc.filters.map((f) => `${f.label}: ${f.value}`).join(`  ${DOT}  `)
    : 'None – everything you can see'
  const meta: PdfNode[][] = [
    ['Generated by', doc.generatedBy],
    ['Generated at', doc.generatedAt],
    ['Filters', filters],
    ['Contents', contents],
  ].map(([k, v]) => [
    { text: k, color: PDF_COLORS.muted, fontSize: 8 },
    { text: pdfInline(v), fontSize: 8.5 },
  ])
  const out: PdfNode[] = [
    {
      columns: [
        { svg: ORBIT_MARK_SVG, width: 30, height: 30 },
        {
          width: '*',
          margin: [10, 0, 0, 0],
          stack: [
            { text: pdfInline((doc.firm || `Orbit ${DOT} Office network`).toUpperCase()), style: 'kicker' },
            { text: pdfInline(doc.title), style: 'title' },
            ...(doc.subtitle ? [{ text: pdfInline(doc.subtitle), style: 'subtitle' }] : []),
          ],
        },
      ],
    },
    {
      canvas: [{ type: 'line', x1: 0, y1: 0, x2: contentWidth(doc.orientation), y2: 0, lineWidth: 0.8, lineColor: PDF_COLORS.border }],
      margin: [0, 10, 0, 8],
    },
    {
      table: { widths: [72, '*'], body: meta },
      layout: { ...detailsLayout, hLineWidth: () => 0, paddingTop: () => 1.5, paddingBottom: () => 1.5 },
    },
  ]
  if (doc.note)
    out.push({
      table: {
        widths: ['*'],
        body: [[{ stack: [{ text: 'Note', bold: true, fontSize: 8, color: PDF_COLORS.primary }, { text: pdfInline(doc.note), fontSize: 9 }] }]],
      },
      layout: boxLayout(PDF_COLORS.primary, PDF_COLORS.noteBg),
      margin: [0, 8, 0, 0],
    })
  if (doc.rowsLeftOut > 0 && !doc.preview)
    out.push({
      table: {
        widths: ['*'],
        body: [
          [
            {
              text: `Some tables are cut: ${fmt(doc.rowsLeftOut)} rows are not in this file. Narrow the filters to export them.`,
              fontSize: 8.5,
              color: STATUS_TEXT.warn,
            },
          ],
        ],
      },
      layout: boxLayout(STATUS_DOT.warn, PDF_COLORS.warnBg),
      margin: [0, 8, 0, 0],
    })
  if (doc.sections.length === 0) out.push({ text: 'Nothing was picked to export.', style: 'empty', margin: [0, 16, 0, 0] })
  return out
}

export function buildPdfDefinition(doc: ExportDocument): PdfDefinition {
  const content: PdfNode[] = [...firstPage(doc)]
  for (const s of doc.sections) content.push(...(s.kind === 'table' ? tableSection(s, doc.orientation) : detailsSection(s, doc.orientation)))
  const runningTitle = pdfInline(doc.subtitle ? `${doc.title} – ${doc.subtitle}` : doc.title)
  const lineTo = contentWidth(doc.orientation)
  return {
    pageSize: 'A4',
    pageOrientation: doc.orientation,
    pageMargins: [MARGIN_X, MARGIN_TOP, MARGIN_X, MARGIN_BOTTOM],
    info: {
      title: doc.title,
      author: doc.generatedBy,
      subject: 'Orbit export',
      creator: 'Orbit',
      producer: 'Orbit',
    },
    defaultStyle: { font: 'Roboto', fontSize: 9, color: PDF_COLORS.text, lineHeight: 1.15 },
    styles: {
      kicker: { fontSize: 7.5, bold: true, color: PDF_COLORS.primary, characterSpacing: 0.8 },
      title: { fontSize: 18, bold: true, margin: [0, 2, 0, 0] },
      subtitle: { fontSize: 10, color: PDF_COLORS.muted, margin: [0, 2, 0, 0] },
      h2: { fontSize: 11.5, bold: true },
      count: { fontSize: 8, color: PDF_COLORS.subtle },
      sectionNote: { fontSize: 8, italics: true, color: PDF_COLORS.muted },
      empty: { fontSize: 8.5, italics: true, color: PDF_COLORS.subtle },
    },
    // Page 2 on: a slim running header, so a loose page still says what it is.
    header: (currentPage) =>
      currentPage === 1
        ? null
        : {
            margin: [MARGIN_X, 20, MARGIN_X, 0],
            columns: [
              { svg: ORBIT_MARK_SVG, width: 11, height: 11 },
              { text: runningTitle, fontSize: 7.5, color: PDF_COLORS.muted, margin: [5, 1, 0, 0], width: '*' },
              {
                text: doc.firm ? pdfInline(doc.firm) : 'Orbit',
                fontSize: 7.5,
                color: PDF_COLORS.subtle,
                alignment: 'right',
                margin: [0, 1, 0, 0],
                width: 'auto',
              },
            ],
          },
    footer: (currentPage, pageCount) => ({
      margin: [MARGIN_X, 12, MARGIN_X, 0],
      stack: [
        { canvas: [{ type: 'line', x1: 0, y1: 0, x2: lineTo, y2: 0, lineWidth: 0.5, lineColor: PDF_COLORS.border }] },
        {
          margin: [0, 5, 0, 0],
          columns: [
            { text: CONFIDENTIAL, fontSize: 7.5, bold: true, color: PDF_COLORS.muted, width: '*' },
            { text: doc.generatedAt, fontSize: 7.5, color: PDF_COLORS.subtle, alignment: 'center', width: '*' },
            { text: `Page ${currentPage} of ${pageCount}`, fontSize: 7.5, color: PDF_COLORS.muted, alignment: 'right', width: '*' },
          ],
        },
      ],
    }),
    content,
    // A section heading never ends a page: it moves to the next one with its table.
    pageBreakBefore: keepHeadingWithTable,
  }
}
