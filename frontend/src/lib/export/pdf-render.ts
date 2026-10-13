// Turns an ExportDocument into PDF bytes with pdfmake. Runs in the PDF worker (pdf.worker.ts), so a long export never
// freezes the tab; also used directly where workers don't exist (unit tests).
import pdfMake from 'pdfmake/build/pdfmake.js'
import { buildPdfDefinition, isDevanagari } from './pdf-definition'
import { PDF_FONTS, PDF_VFS } from './pdf-fonts'
import type { ExportDocument } from './types'

let ready: Promise<void> | null = null

export interface RenderedPdf {
  bytes: Uint8Array
  pages: number
}

type TextFn = (this: MarkedDoc, text: unknown, ...rest: unknown[]) => unknown
interface MarkedDoc {
  text: TextFn
  markContent: (tag: string, options: { actual: string }) => unknown
  endMarkedContent: () => unknown
}

function hasDevanagari(s: string): boolean {
  for (const c of s) if (isDevanagari(c.codePointAt(0) ?? 0)) return true
  return false
}

/**
 * Hindi is drawn with its letters in visual order (a vowel sign before its consonant), so a PDF reader copying the
 * glyphs would give scrambled text. Every Devanagari run is wrapped in a marked-content span with ActualText (the
 * text in typed order), which Chrome, Edge and Acrobat copy and search instead. pdfmake does not expose its PDFKit
 * document, so the method is wrapped once on the document class, found through a tiny first document.
 */
async function addActualText(): Promise<void> {
  const doc = (await pdfMake.createPdf({ content: [' '] }).getStream()) as unknown as MarkedDoc
  const proto = Object.getPrototypeOf(doc) as MarkedDoc
  const original = proto.text
  if (typeof original !== 'function' || typeof proto.markContent !== 'function' || typeof proto.endMarkedContent !== 'function') return
  proto.text = function (this: MarkedDoc, text: unknown, ...rest: unknown[]) {
    if (typeof text !== 'string' || !hasDevanagari(text)) return original.call(this, text, ...rest)
    this.markContent('Span', { actual: text })
    try {
      return original.call(this, text, ...rest)
    } finally {
      this.endMarkedContent()
    }
  }
}

function setUp(): Promise<void> {
  ready ??= (async () => {
    pdfMake.addVirtualFileSystem(PDF_VFS)
    pdfMake.setFonts(PDF_FONTS)
    // Exports hold text only: no image or link is ever fetched from anywhere.
    pdfMake.setUrlAccessPolicy(() => false)
    await addActualText()
  })()
  return ready
}

/** `compress: false` keeps the page streams readable (tests look for the ActualText spans). */
export async function renderPdf(
  doc: ExportDocument,
  onProgress?: (fraction: number) => void,
  opts: { compress?: boolean } = {},
): Promise<RenderedPdf> {
  await setUp()
  const definition: ReturnType<typeof buildPdfDefinition> & { compress?: boolean } = buildPdfDefinition(doc)
  if (opts.compress === false) definition.compress = false
  let pages = 0
  const footer = definition.footer
  definition.footer = (current, count) => {
    pages = count
    return footer(current, count)
  }
  let last = -1
  pdfMake.setProgressCallback(
    onProgress
      ? (p) => {
          // pdfmake calls this for every item it draws: pass on whole percents only.
          const pct = Math.floor(p * 100)
          if (pct !== last) {
            last = pct
            onProgress(pct / 100)
          }
        }
      : undefined,
  )
  try {
    const buffer = await pdfMake.createPdf(definition).getBuffer()
    // A plain copy of its own: the Buffer pdfmake returns can be a view into a larger shared pool.
    return { bytes: new Uint8Array(buffer), pages }
  } finally {
    pdfMake.setProgressCallback(undefined)
  }
}
