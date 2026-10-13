// Turns an ExportDocument into PDF bytes with pdfmake. Runs in the PDF worker (pdf.worker.ts), so a long export never
// freezes the tab; also used directly where workers don't exist (unit tests).
import pdfMake from 'pdfmake/build/pdfmake.js'
import vfs from 'pdfmake/build/vfs_fonts.js'
import { buildPdfDefinition } from './pdf-definition'
import type { ExportDocument } from './types'

let fontsLoaded = false

export interface RenderedPdf {
  bytes: Uint8Array
  pages: number
}

export async function renderPdf(doc: ExportDocument, onProgress?: (fraction: number) => void): Promise<RenderedPdf> {
  if (!fontsLoaded) {
    pdfMake.addVirtualFileSystem(vfs)
    fontsLoaded = true
  }
  const definition = buildPdfDefinition(doc)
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
    const bytes = await pdfMake.createPdf(definition).getBuffer()
    return { bytes: bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes), pages }
  } finally {
    pdfMake.setProgressCallback(undefined)
  }
}
