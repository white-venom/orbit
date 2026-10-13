// The live preview: the real PDF bytes drawn page by page with pdf.js (Apache-2.0), so it looks the same in every
// browser and on phones, and needs no PDF plugin or frame (the dashboard's CSP allows neither). Loaded with the
// Export dialog only.
// The modern build: current Chrome, Edge and Firefox (what the office uses); the legacy build only added polyfills.
import { useEffect, useRef, useState } from 'react'
import { MonitorX } from 'lucide-react'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import type { PDFDocumentProxy } from 'pdfjs-dist'
import { cn } from '@/lib/utils'

/** Pages drawn in the preview; the file has them all. */
export const PREVIEW_PAGES = 25

/** Said when this browser can't draw the preview (pdf.js needs a current browser); the PDF itself is built apart. */
export const PREVIEW_UNAVAILABLE = 'Preview not available in this browser. Download PDF still works.'

// pdf.js loads on its own, the first time a preview is drawn: a browser that can't run it still gets the dialog.
let pdfjsModule: Promise<typeof import('pdfjs-dist')> | null = null
function loadPdfjs() {
  pdfjsModule ??= import('pdfjs-dist').then((m) => {
    m.GlobalWorkerOptions.workerSrc = workerUrl
    return m
  })
  return pdfjsModule
}

async function openPdf(bytes: Uint8Array): Promise<PDFDocumentProxy> {
  const pdfjs = await loadPdfjs()
  // pdf.js moves the buffer to its worker: give it a copy, the bytes are still needed for the download.
  const task = pdfjs.getDocument({
    data: new Uint8Array(bytes),
    // Glyphs are drawn as paths: no fonts to install in the page (and nothing for the CSP to block).
    disableFontFace: true,
    useSystemFonts: false,
    isOffscreenCanvasSupported: false,
    verbosity: 0,
    // pdf.js 6 has no eval path left (the option is gone); kept so an older pdf.js could never use eval either.
    ...({ isEvalSupported: false } as object),
  })
  return task.promise
}

export function PdfPreview({
  bytes,
  landscape,
  onPages,
  className,
}: {
  bytes: Uint8Array | null
  landscape: boolean
  onPages?: (n: number) => void
  className?: string
}) {
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const onPagesRef = useRef(onPages)
  useEffect(() => {
    onPagesRef.current = onPages
  })

  useEffect(() => {
    if (!bytes) return
    let cancelled = false
    // Any failure here (pdf.js can't load or run in this browser, or can't read the file) only costs the preview.
    let opening: Promise<PDFDocumentProxy>
    try {
      opening = openPdf(bytes)
    } catch (e) {
      opening = Promise.reject(e)
    }
    opening.then(
      (d) => {
        if (cancelled) {
          void d.loadingTask.destroy()
          return
        }
        setFailed(null)
        setDoc((old) => {
          void old?.loadingTask.destroy()
          return d
        })
        onPagesRef.current?.(d.numPages)
      },
      (e: unknown) => {
        if (!cancelled) setFailed(e instanceof Error ? e.message : String(e))
      },
    )
    return () => {
      cancelled = true
    }
  }, [bytes])

  // Free pdf.js's memory when the dialog closes.
  const docRef = useRef<PDFDocumentProxy | null>(null)
  useEffect(() => {
    docRef.current = doc
  }, [doc])
  useEffect(() => () => void docRef.current?.loadingTask.destroy(), [])

  if (failed)
    return (
      <div className="flex flex-col items-center gap-2 px-6 py-16 text-center" role="status" data-testid="export-preview-unavailable">
        <MonitorX className="size-6 text-subtle" aria-hidden />
        <p className="text-md font-medium">{PREVIEW_UNAVAILABLE}</p>
        <p className="max-w-[48ch] text-xs text-subtle">Reason: {failed}</p>
      </div>
    )
  const pages = doc ? Math.min(doc.numPages, PREVIEW_PAGES) : 1
  return (
    <div className={cn('flex flex-col items-center gap-4', className)} data-testid="export-preview-pages">
      {Array.from({ length: pages }, (_, i) => (
        <PreviewPage key={i} doc={doc} n={i + 1} total={doc?.numPages ?? 0} landscape={landscape} />
      ))}
      {doc && doc.numPages > PREVIEW_PAGES ? (
        <p className="pb-2 text-center text-xs text-subtle">
          The preview shows the first {PREVIEW_PAGES} of {doc.numPages} pages. The file has them all.
        </p>
      ) : null}
    </div>
  )
}

/** One page: a white sheet at the panel's width, drawn when it scrolls into view (and again for each new file). */
function PreviewPage({ doc, n, total, landscape }: { doc: PDFDocumentProxy | null; n: number; total: number; landscape: boolean }) {
  const wrap = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const [visible, setVisible] = useState(n <= 2)
  const [drawn, setDrawn] = useState(false)

  useEffect(() => {
    const el = wrap.current
    if (!el || typeof IntersectionObserver === 'undefined') {
      setVisible(true)
      return
    }
    const io = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && setVisible(true), { rootMargin: '600px 0px' })
    io.observe(el)
    return () => io.disconnect()
  }, [])

  useEffect(() => {
    if (!doc || !visible || n > doc.numPages) return
    let cancelled = false
    let task: { cancel: () => void; promise: Promise<void> } | null = null
    void (async () => {
      const page = await doc.getPage(n)
      if (cancelled) return
      const target = canvas.current
      const box = wrap.current
      if (!target || !box) return
      const cssWidth = box.clientWidth || 600
      const base = page.getViewport({ scale: 1 })
      const ratio = Math.min(2.5, window.devicePixelRatio || 1)
      const viewport = page.getViewport({ scale: (cssWidth / base.width) * ratio })
      // Draw off screen first, then copy: the old page stays visible until the new one is ready (no flashing).
      const off = document.createElement('canvas')
      off.width = Math.floor(viewport.width)
      off.height = Math.floor(viewport.height)
      task = page.render({ canvas: off, viewport })
      try {
        await task.promise
      } catch {
        return
      }
      if (cancelled) return
      target.width = off.width
      target.height = off.height
      target.getContext('2d')?.drawImage(off, 0, 0)
      setDrawn(true)
    })()
    return () => {
      cancelled = true
      task?.cancel()
    }
  }, [doc, visible, n])

  return (
    <div
      ref={wrap}
      className={cn('relative w-full max-w-[820px] overflow-hidden rounded-sm bg-white shadow-pop ring-1 ring-border', landscape ? 'aspect-[297/210]' : 'aspect-[210/297]')}
    >
      <canvas
        ref={canvas}
        className={cn('block h-full w-full transition-opacity duration-150', drawn ? 'opacity-100' : 'opacity-0')}
        role="img"
        aria-label={total ? `Page ${n} of ${total}` : 'Page being prepared'}
        data-testid="export-preview-page"
      />
      {!drawn ? <div className="skeleton absolute inset-0 rounded-none" aria-hidden /> : null}
    </div>
  )
}
