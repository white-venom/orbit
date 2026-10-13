// The audit's points (T9 review): no row ever vanishes, Hindi prints and copies, cuts are always visible, a download is
// never dropped, a bad value never breaks the export, line breaks stay, safe file names, the font coverage list.
import { describe, expect, it } from 'vitest'
import * as fontkit from 'fontkit'
import robotoRegular from 'pdfmake/build/fonts/Roboto/Roboto-Regular.ttf?inline'
import robotoMedium from 'pdfmake/build/fonts/Roboto/Roboto-Medium.ttf?inline'
import robotoItalic from 'pdfmake/build/fonts/Roboto/Roboto-Italic.ttf?inline'
import { buildDocument, CELL_CAP, defaultChoice, exportFileName, safeFilePart, sectionCounts, setField, toCell, type Rights } from './model'
import { estimateLines, fontRuns, needsRowBreaks, pdfText, robotoHas, rowCountText, tableLayout } from './pdf-definition'
import { PdfMaker } from './pdf-client'
import { pageFilters, setPageFilters, istDayOf } from './page-filters'
import { custom, defineSpec, section, text } from './fields'
import type { DocColumn, ExportDocument } from './types'

const ALL: Rights = { can: () => true, isSuperAdmin: true }
const ch = (cp: number) => String.fromCodePoint(cp)
// "राम शर्मा" (Ram Sharma) from code points, so this file stays plain ASCII.
const RAM = [0x930, 0x93e, 0x92e].map(ch).join('')
const SHARMA = [0x936, 0x930, 0x94d, 0x92e, 0x93e].map(ch).join('')

function doc(rows: string[][], columns: string[], extra: Partial<ExportDocument> = {}): ExportDocument {
  return {
    title: 'Test',
    subtitle: null,
    firm: '',
    generatedBy: 'Super Admin',
    generatedAt: '13 Oct 2026, 17:05 IST',
    filters: [],
    note: '',
    orientation: 'portrait',
    rowsLeftOut: 0,
    preview: false,
    sections: [
      {
        kind: 'table',
        title: 'Rows',
        note: null,
        columns: columns.map((label) => ({ label, align: 'left' as const, mono: false, width: 'normal' as const })),
        rows,
        total: rows.length,
        empty: 'Nothing',
      },
    ],
    ...extra,
  }
}

async function pdfTextOf(bytes: Uint8Array): Promise<string> {
  const pdfjs = await import('pdfjs-dist/legacy/build/pdf.mjs')
  const pdf = await pdfjs.getDocument({ data: bytes.slice(), useSystemFonts: false, disableFontFace: true, verbosity: 0 }).promise
  const parts: string[] = []
  for (let i = 1; i <= pdf.numPages; i++) {
    const page = await pdf.getPage(i)
    parts.push((await page.getTextContent()).items.map((x) => ('str' in x ? x.str : '')).join(' '))
  }
  await pdf.loadingTask.destroy()
  return parts.join('\n')
}

/** The ActualText strings of an uncompressed PDF (marked-content spans around Devanagari runs). */
function actualTexts(bytes: Uint8Array): string[] {
  let raw = ''
  for (const b of bytes) raw += String.fromCharCode(b)
  const out: string[] = []
  let at = raw.indexOf('/ActualText (')
  while (at >= 0) {
    let i = at + '/ActualText ('.length
    let s = ''
    for (; i < raw.length && raw[i] !== ')'; i++) {
      if (raw[i] !== '\\') {
        s += raw[i]
        continue
      }
      const n = raw[++i]
      s += { n: '\n', r: '\r', t: '\t', b: '\b', f: '\f' }[n] ?? n
    }
    // UTF-16BE with a byte order mark.
    let text = ''
    for (let k = 2; k + 1 < s.length; k += 2) text += String.fromCharCode((s.charCodeAt(k) << 8) | s.charCodeAt(k + 1))
    out.push(text)
    at = raw.indexOf('/ActualText (', i)
  }
  return out
}

describe('no row ever vanishes (rows taller than a page)', () => {
  it('lets a table with a tall row break it across pages, short rows stay whole', () => {
    const cols: DocColumn[] = [
      { label: 'Name', align: 'left', mono: false, width: 'normal' },
      { label: 'Script text', align: 'left', mono: true, width: 'wide' },
    ]
    const { widths, fontSize } = tableLayout(cols, [['a', 'b']], 'portrait')
    expect(needsRowBreaks([['a', 'short']], widths, fontSize, 'portrait')).toBe(false)
    expect(needsRowBreaks([['a', 'x '.repeat(3000)]], widths, fontSize, 'portrait')).toBe(true)
    expect(needsRowBreaks([['a', 'line\n'.repeat(200)]], widths, fontSize, 'portrait')).toBe(true)
    expect(estimateLines('a\nb\n\nc', 100, 9)).toBe(4)
  })

  it('keeps a short details block whole with its heading; a long one flows', async () => {
    const { buildPdfDefinition } = await import('./pdf-definition')
    const details = (value: string): ExportDocument => ({
      ...doc([], ['A']),
      sections: [{ kind: 'details', title: 'Hardware', note: null, pairs: [{ label: 'Notes', value, mono: false }], empty: '' }],
    })
    const short = buildPdfDefinition(details('8 GB')).content.at(-1) as { unbreakable?: boolean; stack?: unknown[] }
    expect(short.unbreakable).toBe(true)
    const long = buildPdfDefinition(details('word '.repeat(9000))).content.at(-1) as { unbreakable?: boolean; table?: { dontBreakRows: boolean } }
    expect(long.unbreakable).toBeUndefined()
    expect(long.table?.dontBreakRows).toBe(false)
  })

  it('prints all of a page-tall cell and the row after it', async () => {
    const { renderPdf } = await import('./pdf-render')
    const words = Array.from({ length: 1400 }, (_, i) => `w${i}`).join(' ')
    const tall = `${words} LASTWORD`
    const { bytes, pages } = await renderPdf(doc([['first', tall], ['NEXTROW', 'after']], ['Name', 'Output']))
    const text = await pdfTextOf(bytes)
    expect(pages).toBeGreaterThan(1)
    for (const s of ['first', 'w0', 'w700', 'LASTWORD', 'NEXTROW', 'after']) expect(text).toContain(s)
  }, 60_000)

  it('caps a huge cell with a visible marker and still prints the next row', async () => {
    const huge = 'x'.repeat(30_000)
    const cell = toCell(huge)
    expect(typeof cell === 'string' && cell.length).toBeLessThan(CELL_CAP + 80)
    expect(cell).toContain('20,000 more characters: see them in Orbit')
    const { renderPdf } = await import('./pdf-render')
    const { bytes } = await renderPdf(doc([['big', cell as string], ['NEXTROW', 'ok']], ['Name', 'Body']))
    const text = await pdfTextOf(bytes)
    expect(text).toContain('more characters')
    expect(text).toContain('NEXTROW')
  }, 60_000)
})

describe('Hindi (Devanagari) prints and copies', () => {
  it('cuts text into font runs, and anything neither font has becomes "?"', () => {
    expect(fontRuns(`Name ${RAM} ${SHARMA}`)).toEqual([
      { text: 'Name ', deva: false },
      { text: RAM, deva: true },
      { text: ' ', deva: false },
      { text: SHARMA, deva: true },
    ])
    expect(pdfText(`ok ${ch(0x1f600)} ${ch(0x4e2d)}`)).toBe('ok ? ?')
    expect(pdfText(`a ${ch(0x2192)} b`)).toBe(`a ${ch(0x203a)} b`)
  })

  it('embeds Noto Sans Devanagari: the glyphs are real and the typed text is in ActualText', async () => {
    const { renderPdf } = await import('./pdf-render')
    const { bytes } = await renderPdf(doc([[`${RAM} ${SHARMA}`, 'PC-01']], ['User', 'PC']), undefined, { compress: false })
    const text = await pdfTextOf(bytes)
    // pdf.js reads the glyphs in drawing order; every letter must be there (no empty boxes).
    for (const c of `${RAM}${SHARMA}`.replace(ch(0x94d), '')) expect(text).toContain(c)
    expect(text).toContain('PC-01')
    const actual = actualTexts(bytes)
    expect(actual).toContain(RAM)
    expect(actual).toContain(SHARMA)
    expect(new TextDecoder('latin1').decode(bytes)).toMatch(/NotoSansDevanagari/)
  }, 60_000)

  it('prints Hindi in the title, the firm name, a bold (critical) cell and a details value', async () => {
    const { renderPdf } = await import('./pdf-render')
    const d: ExportDocument = doc([[`${RAM} PC`, 'x']], ['User', 'State'], { title: `${SHARMA} report`, firm: `${RAM} Broking`, subtitle: SHARMA, note: RAM })
    const table = d.sections[0]
    if (table.kind !== 'table') throw new Error('table expected')
    table.rows[0][1] = { t: SHARMA, s: 'crit' }
    d.sections.push({ kind: 'details', title: SHARMA, note: null, pairs: [{ label: RAM, value: { t: SHARMA, s: 'crit' }, mono: false }], empty: '' })
    const { bytes, pages } = await renderPdf(d, undefined, { compress: false })
    expect(pages).toBeGreaterThanOrEqual(1)
    const raw = new TextDecoder('latin1').decode(bytes)
    // Both Noto faces are embedded: regular, and the semi-bold used for bold (titles, critical states).
    expect(raw).toMatch(/\/BaseFont \/[A-Z]{6}\+NotoSansDevanagari-Regular/)
    expect(raw).toMatch(/\/BaseFont \/[A-Z]{6}\+NotoSansDevanagari-SemiBold/)
    const actual = actualTexts(bytes)
    for (const s of [RAM, SHARMA]) expect(actual).toContain(s)
    expect(actual.length).toBeGreaterThanOrEqual(8)
  }, 60_000)

  it('both Noto faces can be read, shaped and subset with their outlines (fontkit inside pdfmake)', async () => {
    const { PDF_VFS, PDF_FONTS } = await import('./pdf-fonts')
    const deva = PDF_FONTS.NotoDeva
    for (const file of new Set([deva.normal, deva.bold])) {
      const bin = atob(PDF_VFS[file])
      const buf = new Uint8Array(bin.length)
      for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i)
      const font = fontkit.create(buf) as unknown as {
        layout: (s: string) => { glyphs: { path: { commands: unknown[] } }[] }
        createSubset: () => { includeGlyph: (g: unknown) => void; encode: () => Uint8Array }
      }
      const run = font.layout(SHARMA)
      expect(run.glyphs.some((g) => g.path.commands.length > 0), file).toBe(true)
      const sub = font.createSubset()
      for (const g of run.glyphs) sub.includeGlyph(g)
      const again = fontkit.create(sub.encode()) as unknown as { getGlyph: (i: number) => { path: { commands: unknown[] } } }
      expect(again.getGlyph(1).path.commands.length, `${file} subset keeps outlines`).toBeGreaterThan(0)
    }
  })

  it('the Roboto coverage list matches the fonts', () => {
    const fonts = [robotoRegular, robotoMedium, robotoItalic].map((u) => {
      const b64 = String(u).slice(String(u).indexOf(',') + 1)
      const bin = atob(b64)
      const buf = new Uint8Array(bin.length)
      for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i)
      return fontkit.create(buf)
    })
    const skip = new Set([0xee01, 0xee02, 0xf6c3, 0xfeff, 0xfffc]) // private use, BOM, object mark: never printed
    for (let cp = 0x20; cp <= 0xffff; cp++) {
      if (skip.has(cp)) continue
      const has = fonts.every((f) => f.hasGlyphForCodePoint(cp))
      if (has !== robotoHas(cp)) throw new Error(`U+${cp.toString(16)}: fonts ${has}, list ${robotoHas(cp)}`)
    }
  }, 60_000)
})

describe('cuts are always visible', () => {
  const spec = defineSpec<{ items: string[]; total: number }>({
    page: 'test-cut',
    title: 'Cut',
    load: async () => ({ items: [], total: 0 }),
    sections: [
      section<{ items: string[]; total: number }, string>({
        key: 'list',
        title: 'List',
        rows: (d) => d.items,
        total: (d) => d.total,
        fields: [text('v', 'Value', (s) => s)],
      }),
    ],
  })
  const data = { items: ['a', 'b', 'c'], total: 12_340 }

  it('counts the server total for a paged list loaded in part', () => {
    expect(sectionCounts(spec, data, {}, ALL)).toEqual({ list: { rows: 3, total: 12_340, printed: 3 } })
    const { doc: d, rows, totalRows } = buildDocument(spec, data, defaultChoice(spec), {}, ALL, { title: '', generatedBy: 'x', generatedAt: 0, filters: [] })
    expect(rows).toBe(3)
    expect(totalRows).toBe(12_340)
    expect(d.rowsLeftOut).toBe(12_337)
    expect(rowCountText(d.sections[0])).toBe('3 of 12,340 rows')
  })

  it('prints the "Some tables are cut" box on the first page', async () => {
    const { buildPdfDefinition } = await import('./pdf-definition')
    const { doc: d } = buildDocument(spec, data, defaultChoice(spec), {}, ALL, { title: '', generatedBy: 'x', generatedAt: 0, filters: [] })
    expect(JSON.stringify(buildPdfDefinition(d).content)).toContain('12,337 rows are not in this file')
  })
})

describe('a download is never dropped', () => {
  const d = (title: string) => doc([['a']], ['A'], { title })
  it('replaces waiting previews, never a waiting save', async () => {
    const calls: string[] = []
    let release: () => void = () => undefined
    const maker = new PdfMaker(async (x) => {
      calls.push(x.title)
      if (x.title === 'preview 1') await new Promise<void>((r) => (release = r))
      return { bytes: new Uint8Array([37]), pages: 1 }
    }, false)
    const p1 = maker.render(d('preview 1'))
    const save = maker.render(d('save'), undefined, 'save')
    const p2 = maker.render(d('preview 2'))
    maker.dropQueued()
    release()
    await expect(p1).resolves.toMatchObject({ pages: 1 })
    await expect(save).resolves.toMatchObject({ pages: 1 })
    await expect(p2).rejects.toThrow('Replaced by a newer preview')
    expect(calls).toEqual(['preview 1', 'save'])
    maker.dispose()
    await expect(maker.render(d('late'), undefined, 'save')).rejects.toThrow('Closed')
  })
})

describe('bad values and line breaks', () => {
  const spec = defineSpec<{ rows: { a: unknown }[] }>({
    page: 'test-bad',
    title: 'Bad',
    load: async () => ({ rows: [] }),
    sections: [
      section<{ rows: { a: unknown }[] }, { a: unknown }>({
        key: 't',
        title: 'T',
        rows: (d) => d.rows,
        fields: [
          custom('obj', 'Object', (r) => r.a as never),
          custom('boom', 'Throws', () => {
            throw new Error('newer agent value')
          }),
          text('ml', 'Multi', () => 'line one\r\n  line two  \n\n\n\nline three', { multiline: true }),
          text('one', 'One line', () => 'line one\nline two'),
        ],
      }),
      section<{ rows: { a: unknown }[] }, { a: unknown }>({
        key: 'broken',
        title: 'Broken',
        rows: () => {
          throw new Error('no rows today')
        },
        fields: [text('x', 'X', () => 'x')],
      }),
    ],
  })

  it('prints any value as text, a throwing field as a dash, and a broken section with its reason', () => {
    const { doc: d } = buildDocument(spec, { rows: [{ a: { ram_gb: 8, disks: ['C:', 'D:'] } }] }, defaultChoice(spec), {}, ALL, {
      title: '',
      generatedBy: 'x',
      generatedAt: 0,
      filters: [],
    })
    const t = d.sections[0]
    if (t.kind !== 'table') throw new Error('table expected')
    expect(t.rows[0]).toEqual(['ram gb: 8; disks: C:, D:', '—', 'line one\n  line two\n\nline three', 'line one line two'])
    expect(t.columns[2].multiline).toBe(true)
    expect(d.sections[1].note).toBe('This part could not be made: no rows today')
  })
})

describe('file names and the page filters', () => {
  it('names the file after the device or job, made safe', () => {
    const now = Date.parse('2026-10-13T06:00:00Z')
    expect(exportFileName('device', now, 'HO-R1-PC01')).toBe('Orbit-device-HO-R1-PC01-2026-10-13.pdf')
    expect(exportFileName('job', now, 'job-42')).toBe('Orbit-job-job-42-2026-10-13.pdf')
    expect(safeFilePart('..\\evil/name: *?"<>|')).toBe('evil-name')
    expect(safeFilePart(`${RAM} PC`)).toBe('PC')
    expect(exportFileName('device', now, '   ')).toBe('Orbit-device-2026-10-13.pdf')
  })

  it("collects the filters a page's parts report", () => {
    setPageFilters('logins', 'a', { username: 'neha', range: '30d' })
    setPageFilters('logins', 'b', { event: 'failed' })
    expect(pageFilters('logins')).toEqual({ username: 'neha', range: '30d', event: 'failed' })
    setPageFilters('logins', 'a', null)
    setPageFilters('logins', 'b', null)
    expect(pageFilters('logins')).toEqual({})
    expect(istDayOf('2026-10-12T19:00:00Z')).toBe('2026-10-13')
  })

  it('remembers field choices with the new fields', () => {
    const spec = defineSpec<null>({ page: 'x', title: 'X', load: async () => null, sections: [section<null, string>({ key: 's', title: 'S', rows: () => [], fields: [text('a', 'A', () => 'a')] })] })
    expect(setField(defaultChoice(spec), 's', 'a', false).sections.s.fields).toEqual([])
  })
})
