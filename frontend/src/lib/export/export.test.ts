import { describe, expect, it, vi } from 'vitest'
import type { Branch, Permission } from '@/lib/types'
import {
  availableSections,
  buildDocument,
  chosenSections,
  cutNote,
  defaultChoice,
  exportFileName,
  fetchAllPages,
  filterSummary,
  initialFilters,
  istDayEnd,
  istDayStart,
  matchesText,
  mergeChoice,
  pickedFields,
  setAllFields,
  setField,
  setSectionOn,
  toCell,
  type Rights,
} from './model'
import { buildPdfDefinition, CONFIDENTIAL, contentWidth, keepHeadingWithTable, pdfText, STATUS_TEXT, tableLayout } from './pdf-definition'
import { defineSpec, num, section, status, text, time } from './fields'
import type { DocColumn, ExportDocument } from './types'

interface Row {
  name: string
  ip: string | null
  online: boolean
  seen: string | null
  count: number
}

const ROWS: Row[] = [
  { name: 'HO-R1-PC01', ip: '192.168.5.10', online: true, seen: '2026-10-13T04:30:00Z', count: 1200 },
  { name: 'HO-R1-PC02', ip: null, online: false, seen: null, count: 0 },
  { name: 'BR1-R2-PC05', ip: '192.168.72.5', online: true, seen: '2026-10-12T18:30:00Z', count: 7 },
]

const spec = defineSpec<{ rows: Row[]; host: string }>({
  page: 'test-page',
  title: 'Test export',
  filters: [
    { key: 'q', label: 'Search', type: 'text' },
    { key: 'online', label: 'Status', type: 'select', options: [{ value: 'online', label: 'Online' }], allLabel: 'Any' },
    { key: 'branch_id', label: 'Branch', type: 'branch' },
    { key: 'room_id', label: 'Room', type: 'room' },
    { key: 'from', label: 'From', type: 'date', default: '2026-10-01' },
  ],
  load: async () => ({ rows: ROWS, host: 'HO-R1-PC01' }),
  sections: [
    section<{ rows: Row[]; host: string }, Row>({
      key: 'list',
      title: 'Devices',
      rows: (d, f) => d.rows.filter((r) => matchesText(f.q ?? '', r.name, r.ip) && (!f.online || r.online)),
      fields: [
        text('name', 'Hostname', (r) => r.name, { width: 'wide' }),
        status('state', 'Status', (r) => (r.online ? { kind: 'ok', label: 'Online' } : { kind: 'crit', label: 'Offline' })),
        text('ip', 'IP address', (r) => r.ip, { mono: true }),
        time('seen', 'Last seen', (r) => r.seen, { optional: true }),
        num('count', 'Events', (r) => r.count),
      ],
    }),
    section<{ rows: Row[]; host: string }, { host: string }>({
      key: 'summary',
      title: 'Summary',
      kind: 'details',
      rows: (d) => [{ host: d.host }],
      fields: [text('host', 'Host', (r) => r.host)],
    }),
    section<{ rows: Row[]; host: string }, Row>({
      key: 'secret',
      title: 'Audit only',
      perm: 'audit.view',
      optional: true,
      rows: (d) => d.rows,
      fields: [text('name', 'Name', (r) => r.name)],
    }),
    section<{ rows: Row[]; host: string }, Row>({
      key: 'admin',
      title: 'Super admins only',
      superOnly: true,
      rows: (d) => d.rows,
      fields: [text('name', 'Name', (r) => r.name)],
    }),
    section<{ rows: Row[]; host: string }, Row>({
      key: 'never',
      title: 'Not for this data',
      when: () => false,
      rows: (d) => d.rows,
      fields: [text('name', 'Name', (r) => r.name)],
    }),
  ],
})

const DATA = { rows: ROWS, host: 'HO-R1-PC01' }

function rights(perms: Permission[], superAdmin = false): Rights {
  return { can: (p) => superAdmin || perms.includes(p), isSuperAdmin: superAdmin }
}

const TREE: Branch[] = [
  { id: 1, name: 'Head office', code: 'HO', is_head_office: true, online: 0, total: 0, rooms: [{ id: 11, branch_id: 1, name: 'Dealing', code: 'R1', online: 0, total: 0 }] },
  { id: 2, name: 'Branch 1', code: 'BR1', is_head_office: false, online: 0, total: 0, rooms: [] },
]

const NOW = Date.parse('2026-10-13T11:35:00Z') // 17:05 IST

describe('rights and sections', () => {
  it('shows a section only with its right, super admins see all, `when` hides what does not apply', () => {
    expect(availableSections(spec, rights(['devices.view']), DATA).map((s) => s.key)).toEqual(['list', 'summary'])
    expect(availableSections(spec, rights(['audit.view']), DATA).map((s) => s.key)).toEqual(['list', 'summary', 'secret'])
    expect(availableSections(spec, rights([], true), DATA).map((s) => s.key)).toEqual(['list', 'summary', 'secret', 'admin'])
    // Before the data is loaded `when` can't be asked: the section is listed until then.
    expect(availableSections(spec, rights([], true)).map((s) => s.key)).toContain('never')
  })
})

describe('the choice', () => {
  it('starts with the non-optional sections and fields', () => {
    const c = defaultChoice(spec)
    expect(c.sections.list).toEqual({ on: true, fields: ['name', 'state', 'ip', 'count'] })
    expect(c.sections.secret.on).toBe(false)
    expect(c.orientation).toBe('portrait')
  })

  it('lays a saved choice over the defaults, dropping what the page no longer has', () => {
    const saved = { orientation: 'landscape', sections: { list: { on: true, fields: ['seen', 'gone', 'name'] }, removed: { on: true, fields: [] } } }
    const c = mergeChoice(spec, saved)
    expect(c.orientation).toBe('landscape')
    expect(c.sections.list.fields).toEqual(['seen', 'name'])
    expect(c.sections.removed).toBeUndefined()
    expect(c.sections.summary.on).toBe(true)
    expect(mergeChoice(spec, 'garbage')).toEqual(defaultChoice(spec))
    expect(mergeChoice(spec, { orientation: 'sideways' }).orientation).toBe('portrait')
  })

  it('ticks fields and sections, all / none, and prints fields in the spec order', () => {
    let c = defaultChoice(spec)
    c = setField(c, 'list', 'seen', true)
    c = setField(c, 'list', 'ip', false)
    const list = spec.sections[0]
    expect(pickedFields(list, c).map((f) => f.key)).toEqual(['name', 'state', 'seen', 'count'])
    c = setAllFields(c, list, false)
    expect(pickedFields(list, c)).toEqual([])
    // A ticked section without fields is left out.
    expect(chosenSections(spec, c, rights([], true), DATA).map((s) => s.key)).toEqual(['summary', 'admin'])
    c = setAllFields(c, list, true)
    c = setSectionOn(c, 'summary', false)
    expect(chosenSections(spec, c, rights([], true), DATA).map((s) => s.key)).toEqual(['list', 'admin'])
  })

  it('remembers the choice per page in this browser', async () => {
    const { saveChoice, loadChoice } = await import('./model')
    const c = setField(defaultChoice(spec), 'list', 'seen', true)
    saveChoice(spec.page, { ...c, orientation: 'landscape' })
    expect(loadChoice(spec).orientation).toBe('landscape')
    expect(loadChoice(spec).sections.list.fields).toContain('seen')
    window.localStorage.removeItem('orbit.export.v1.test-page')
  })
})

describe('filters', () => {
  it("start from the page's own filters, then the defaults", () => {
    expect(initialFilters(spec, { q: 'pc0', online: null, branch_id: 1 })).toEqual({ q: 'pc0', online: '', branch_id: '1', room_id: '', from: '2026-10-01' })
  })

  it('are written out in words for the first page', () => {
    const f = { q: 'pc0', online: 'online', branch_id: '1', room_id: '11', from: '2026-10-01' }
    expect(filterSummary(spec, f, TREE)).toEqual([
      { label: 'Search', value: '“pc0”' },
      { label: 'Status', value: 'Online' },
      { label: 'Branch', value: 'Head office' },
      { label: 'Room', value: 'Head office › Dealing' },
      { label: 'From', value: '01 Oct 2026' },
    ])
    expect(filterSummary(spec, { q: '  ', online: '', branch_id: '', room_id: '', from: '' })).toEqual([])
  })

  it('turn IST days into the API times', () => {
    expect(istDayStart('2026-10-13')).toBe('2026-10-12T18:30:00.000Z')
    expect(istDayEnd('2026-10-13')).toBe('2026-10-13T18:29:59.999Z')
    expect(istDayStart('')).toBeUndefined()
  })
})

describe('the document', () => {
  const opts = { title: '', generatedBy: 'Super Admin', generatedAt: NOW, filters: [{ label: 'Search', value: '“pc”' }], firm: ' Acme Broking ' }

  it('has the chosen sections, fields in order, cells as text and status', () => {
    const c = setField(defaultChoice(spec), 'list', 'seen', true)
    const { doc, rows, sectionKeys } = buildDocument(spec, DATA, c, { q: '', online: '' }, rights(['devices.view']), opts)
    expect(doc.title).toBe('Test export')
    expect(doc.firm).toBe('Acme Broking')
    expect(doc.generatedAt).toBe('13 Oct 2026, 17:05 IST')
    expect(sectionKeys).toEqual(['list', 'summary'])
    expect(rows).toBe(3)
    const t = doc.sections[0]
    if (t.kind !== 'table') throw new Error('table expected')
    expect(t.columns.map((col) => col.label)).toEqual(['Hostname', 'Status', 'IP address', 'Last seen', 'Events'])
    expect(t.columns[4].align).toBe('right')
    expect(t.rows[0]).toEqual(['HO-R1-PC01', { t: 'Online', s: 'ok' }, '192.168.5.10', '13 Oct 2026, 10:00', '1,200'])
    expect(t.rows[1]).toEqual(['HO-R1-PC02', { t: 'Offline', s: 'crit' }, '—', '—', '0'])
    const d = doc.sections[1]
    expect(d.kind === 'details' && d.pairs).toEqual([{ label: 'Host', value: 'HO-R1-PC01', mono: false }])
  })

  it('applies the filters and the row limit, and counts what was left out', () => {
    const { doc, rows, totalRows } = buildDocument(spec, DATA, defaultChoice(spec), { q: 'ho-r1', online: '' }, rights([]), { ...opts, rowLimit: 1 })
    const t = doc.sections[0]
    expect(t.kind === 'table' && t.rows.length).toBe(1)
    expect(t.kind === 'table' && t.total).toBe(2)
    expect(rows).toBe(1)
    expect(totalRows).toBe(2)
    expect(doc.rowsLeftOut).toBe(1)
  })

  it('makes cells from any value', () => {
    expect(toCell(null)).toBe('—')
    expect(toCell('  ')).toBe('—')
    expect(toCell(true)).toBe('Yes')
    expect(toCell(0)).toBe('0')
    expect(toCell('a\n b')).toBe('a b')
    expect(toCell({ status: 'warn', text: '' })).toEqual({ t: '—', s: 'warn' })
  })

  it('names the file Orbit-<page>-<IST date>.pdf', () => {
    expect(exportFileName('devices', Date.parse('2026-10-13T20:00:00Z'))).toBe('Orbit-devices-2026-10-14.pdf')
    expect(exportFileName('Audit Log!', NOW)).toBe('Orbit-audit-log-2026-10-13.pdf')
  })
})

describe('loading many rows', () => {
  it('pages through a list up to the cap, with progress', async () => {
    const all = Array.from({ length: 1234 }, (_, i) => i)
    const calls: [number, number][] = []
    const progress = vi.fn()
    const r = await fetchAllPages(
      async (offset, limit) => {
        calls.push([offset, limit])
        return { items: all.slice(offset, offset + limit), total: all.length }
      },
      { cap: 1100, pageSize: 500, onProgress: progress },
    )
    expect(r.items.length).toBe(1100)
    expect(r.total).toBe(1234)
    expect(calls).toEqual([
      [0, 500],
      [500, 500],
      [1000, 100],
    ])
    expect(progress).toHaveBeenLastCalledWith(1100, 1234)
    expect(cutNote(1100, 1234, 'events')).toBe('Newest 1,100 of 1,234 events. Narrow the filters (dates, branch) to export the rest.')
    expect(cutNote(5, 5, 'events')).toBeNull()
  })

  it('stops when cancelled', async () => {
    const ac = new AbortController()
    ac.abort()
    await expect(fetchAllPages(async () => ({ items: [1], total: 9 }), { signal: ac.signal })).rejects.toThrow('Cancelled')
  })
})

describe('the PDF definition', () => {
  const doc: ExportDocument = {
    title: 'Devices',
    subtitle: 'Head office',
    firm: 'Acme Broking',
    generatedBy: 'Super Admin',
    generatedAt: '13 Oct 2026, 17:05 IST',
    filters: [{ label: 'Branch', value: 'Head office' }],
    note: 'For the IT review',
    orientation: 'landscape',
    rowsLeftOut: 0,
    preview: false,
    sections: [
      {
        kind: 'table',
        title: 'Devices',
        note: null,
        columns: [
          { label: 'Hostname', align: 'left', mono: false, width: 'wide' },
          { label: 'Status', align: 'left', mono: false, width: 'narrow' },
        ],
        rows: [
          ['HO-R1-PC01', { t: 'Offline', s: 'crit' }],
          ['HO-R1-PC02', '—'],
        ],
        total: 2,
        empty: 'Nothing',
      },
      { kind: 'table', title: 'Empty', note: 'A note', columns: [{ label: 'X', align: 'left', mono: false, width: 'normal' }], rows: [], total: 0, empty: 'Nothing here.' },
    ],
  }

  it('puts the mark, firm, title, who, when, filters and contents on the first page', () => {
    const def = buildPdfDefinition(doc)
    const flat = JSON.stringify(def.content)
    for (const s of ['ACME BROKING', '"Devices"', 'Head office', 'Super Admin', '13 Oct 2026, 17:05 IST', 'Branch: Head office', 'Devices (2)', 'For the IT review', '<svg'])
      expect(flat).toContain(s)
    expect(def.pageOrientation).toBe('landscape')
    expect(def.pageSize).toBe('A4')
    expect(def.info.title).toBe('Devices')
  })

  it('has a running header from page 2 and a footer with the page numbers and the confidentiality line', () => {
    const def = buildPdfDefinition(doc)
    expect(def.header(1, 3)).toBeNull()
    expect(JSON.stringify(def.header(2, 3))).toContain('Devices – Head office')
    const footer = JSON.stringify(def.footer(2, 5))
    expect(footer).toContain('Page 2 of 5')
    expect(footer).toContain(CONFIDENTIAL)
    expect(footer).toContain('13 Oct 2026, 17:05 IST')
  })

  it('repeats table headers, keeps rows whole, colours status words and prints empty sections', () => {
    const def = buildPdfDefinition(doc)
    const table = def.content.find((n) => typeof n === 'object' && !Array.isArray(n) && 'table' in n && (n as { layout?: unknown }).layout !== undefined && JSON.stringify(n).includes('HO-R1-PC01')) as {
      table: { headerRows: number; dontBreakRows: boolean; body: unknown[][] }
    }
    expect(table.table.headerRows).toBe(1)
    expect(table.table.dontBreakRows).toBe(true)
    expect(JSON.stringify(table.table.body[1][1])).toContain(STATUS_TEXT.crit)
    expect(JSON.stringify(table.table.body[1][1])).toContain('Offline')
    expect(JSON.stringify(def.content)).toContain('Nothing here.')
  })

  it('moves a heading to the next page when its table starts there', () => {
    expect(keepHeadingWithTable({ headlineLevel: 1 }, { getFollowingNodesOnPage: () => [{}] })).toBe(true)
    expect(keepHeadingWithTable({ headlineLevel: 1 }, { getFollowingNodesOnPage: () => [{ table: {} }] })).toBe(false)
    expect(keepHeadingWithTable({}, { getFollowingNodesOnPage: () => [] })).toBe(false)
  })

  it('sizes columns to fit the page, wide columns get more room, header words never break', () => {
    const cols: DocColumn[] = [
      { label: 'Hostname', align: 'left', mono: false, width: 'wide' },
      { label: 'IP', align: 'left', mono: true, width: 'normal' },
      { label: 'Uptime', align: 'right', mono: false, width: 'narrow' },
    ]
    const rows = Array.from({ length: 50 }, (_, i) => [`HO-R1-PC${i}-WITH-A-LONG-NAME`, '192.168.5.10', '3d 4h'])
    const { widths, fontSize } = tableLayout(cols, rows, 'portrait')
    const padding = cols.length * 8
    expect(widths.reduce((a, b) => a + b, 0) + padding).toBeLessThanOrEqual(contentWidth('portrait') + 0.5)
    expect(widths[0]).toBeGreaterThan(widths[1])
    expect(fontSize).toBeGreaterThanOrEqual(6)
    expect(fontSize).toBeLessThanOrEqual(9)
    // Many columns: a smaller font, but every header word still fits.
    const many: DocColumn[] = Array.from({ length: 12 }, (_, i) => ({ label: `Column ${i} Description`, align: 'left', mono: false, width: 'normal' }))
    const wide = tableLayout(many, [many.map(() => 'a somewhat longer value here')], 'landscape')
    expect(wide.fontSize).toBeLessThan(9)
    expect(Math.min(...wide.widths)).toBeGreaterThanOrEqual('Description'.length * wide.fontSize * 0.6)
    expect(wide.widths.reduce((a, b) => a + b, 0) + many.length * 8).toBeLessThanOrEqual(contentWidth('landscape') + 0.5)
    // Too many columns for their words: still never wider than the page.
    const tooMany: DocColumn[] = Array.from({ length: 30 }, () => ({ label: 'Description', align: 'left', mono: false, width: 'normal' }))
    const squeezed = tableLayout(tooMany, [], 'portrait')
    expect(squeezed.fontSize).toBe(6)
    expect(squeezed.widths.reduce((a, b) => a + b, 0) + tooMany.length * 8).toBeLessThanOrEqual(contentWidth('portrait') + 0.5)
  })

  it('writes characters the font lacks with ones it has, and lets long values wrap', () => {
    expect(pdfText('Head office → Dealing')).toBe('Head office › Dealing')
    const path = pdfText('C:\\Users\\sujeet\\AppData\\Local\\Temp\\orbit-very-long-file-name.log')
    expect(path).toContain('\u200b')
    expect(path.replace(/\u200b/g, '')).toBe('C:\\Users\\sujeet\\AppData\\Local\\Temp\\orbit-very-long-file-name.log')
    expect(pdfText('short words stay')).toBe('short words stay')
  })
})

describe('the PDF file', () => {
  it('is a real PDF with the chosen columns and the page count', async () => {
    const { renderPdf } = await import('./pdf-render')
    const c = setField(defaultChoice(spec), 'list', 'ip', false)
    const { doc } = buildDocument(spec, DATA, c, {}, rights([]), { title: 'Devices export', generatedBy: 'Super Admin', generatedAt: NOW, filters: [] })
    const progress = vi.fn()
    const { bytes, pages } = await renderPdf(doc, progress)
    expect(new TextDecoder().decode(bytes.slice(0, 5))).toBe('%PDF-')
    expect(pages).toBe(1)
    expect(progress).toHaveBeenCalled()
    const pdfjs = await import('pdfjs-dist/legacy/build/pdf.mjs')
    const pdf = await pdfjs.getDocument({ data: bytes.slice(), useSystemFonts: false, disableFontFace: true }).promise
    const page = await pdf.getPage(1)
    const text = (await page.getTextContent()).items.map((i) => ('str' in i ? i.str : '')).join(' ')
    for (const s of ['Devices export', 'Hostname', 'Status', 'Events', 'HO-R1-PC01', 'Offline', 'Page 1 of 1', 'Confidential – internal use'])
      expect(text).toContain(s)
    expect(text).not.toContain('IP address')
    await pdf.loadingTask.destroy()
  }, 30_000)
})
