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
const CELL_PAD_X = 4
const CELL_PAD_Y = 2.6
const DOT = '·'

/** Characters the embedded font (Roboto) has no glyph for, written with ones it has. */
const REPLACE: [RegExp, string][] = [
  [/→/g, '›'],
  [/←/g, '‹'],
  [/⇒/g, '›'],
  [/↓/g, 'down '],
  [/↑/g, 'up '],
  [/[\u202f\u2007]/g, ' '],
  [/[✓✔]/g, 'Yes'],
  [/[✕✗✘]/g, 'No'],
]
const ZWSP = '\u200b'

/** Text safe for the PDF font, with break points inside long unbroken values (paths, keys, MAC lists), so a cell
 *  wraps instead of running over its neighbour. */
export function pdfText(s: string): string {
  let out = s
  for (const [re, to] of REPLACE) out = out.replace(re, to)
  return out.replace(/\S{18,}/g, (tok) => {
    // Break after separators, then every 12 characters of a long run without one.
    const soft = tok.replace(/([\\/._\-:,;=&?@|+])/g, `$1${ZWSP}`)
    return soft
      .split(ZWSP)
      .map((part) => (part.length > 14 ? part.replace(/(.{12})/g, `$1${ZWSP}`) : part))
      .join(ZWSP)
  })
}

function cellLen(c: DocCell): number {
  return typeof c === 'string' ? c.length : c.t.length + 2
}

function cellText(c: DocCell): string {
  return typeof c === 'string' ? c : c.t
}

function longestWord(s: string): number {
  return Math.max(1, ...s.split(/\s+/).map((w) => w.length))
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

function textCell(c: DocCell, col: Pick<DocColumn, 'align' | 'mono'>, fontSize: number): Record<string, unknown> {
  const base = { alignment: col.align, fontSize: col.mono ? fontSize - 0.5 : fontSize }
  if (typeof c === 'string') {
    return c === DASH ? { ...base, text: DASH, color: PDF_COLORS.subtle } : { ...base, text: pdfText(c) }
  }
  return {
    ...base,
    text: [
      { text: '● ', color: STATUS_DOT[c.s], fontSize: fontSize - 1.5 },
      { text: pdfText(c.t), color: STATUS_TEXT[c.s], bold: c.s === 'crit' },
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
      text: [{ text: pdfText(s.title), style: 'h2' }, ...(count ? [{ text: `    ${count}`, style: 'count' }] : [])],
      // Never alone at the bottom of a page: pageBreakBefore moves it to the page where its table starts.
      ...(keepWithTable ? { headlineLevel: 1 } : {}),
      margin: [0, 14, 0, 4],
    },
  ]
  if (s.note) out.push({ text: pdfText(s.note), style: 'sectionNote', margin: [0, 0, 0, 4] })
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
  if (s.rows.length === 0) return [...sectionHeading(s, false), { text: s.empty, style: 'empty' }]
  const { fontSize, widths } = tableLayout(s.columns, s.rows, orientation)
  const header = s.columns.map((c) => ({
    text: pdfText(c.label),
    bold: true,
    fontSize: Math.max(6, fontSize - 0.5),
    color: PDF_COLORS.muted,
    alignment: c.align,
  }))
  const body = s.rows.map((r) => s.columns.map((c, i) => textCell(r[i] ?? DASH, c, fontSize)))
  return [
    ...sectionHeading(s, true),
    {
      // The header row repeats on every page; a row is never split across two pages.
      table: { headerRows: 1, keepWithHeaderRows: 1, dontBreakRows: true, widths, body: [header, ...body] },
      layout: zebraLayout,
      fontSize,
    },
  ]
}

function detailsSection(s: Extract<DocSection, { kind: 'details' }>, orientation: Orientation): PdfNode[] {
  if (s.pairs.length === 0) return [...sectionHeading(s, false), { text: s.empty, style: 'empty' }]
  type Pair = (typeof s.pairs)[number]
  const label = (p: Pair) => ({ text: pdfText(p.label), color: PDF_COLORS.muted, fontSize: 8.5 })
  const value = (p: Pair) => textCell(p.value, { align: 'left', mono: p.mono }, 9)
  // Landscape: two pairs per line, so a short list doesn't leave half the page empty.
  const twoUp = orientation === 'landscape' && s.pairs.length > 4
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
  return [
    ...sectionHeading(s, true),
    {
      table: { dontBreakRows: true, widths: twoUp ? [110, '*', 110, '*'] : [150, '*'], body },
      layout: detailsLayout,
    },
  ]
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
    { text: pdfText(v), fontSize: 8.5 },
  ])
  const out: PdfNode[] = [
    {
      columns: [
        { svg: ORBIT_MARK_SVG, width: 30, height: 30 },
        {
          width: '*',
          margin: [10, 0, 0, 0],
          stack: [
            { text: (doc.firm ? pdfText(doc.firm) : `Orbit ${DOT} Office network`).toUpperCase(), style: 'kicker' },
            { text: pdfText(doc.title), style: 'title' },
            ...(doc.subtitle ? [{ text: pdfText(doc.subtitle), style: 'subtitle' }] : []),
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
        body: [[{ stack: [{ text: 'Note', bold: true, fontSize: 8, color: PDF_COLORS.primary }, { text: pdfText(doc.note), fontSize: 9 }] }]],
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
  const runningTitle = pdfText(doc.subtitle ? `${doc.title} – ${doc.subtitle}` : doc.title)
  const lineTo = contentWidth(doc.orientation)
  return {
    pageSize: 'A4',
    pageOrientation: doc.orientation,
    pageMargins: [MARGIN_X, 50, MARGIN_X, 44],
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
                text: doc.firm ? pdfText(doc.firm) : 'Orbit',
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
