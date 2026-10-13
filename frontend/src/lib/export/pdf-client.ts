// The page side of the PDF worker: one worker per open Export dialog, one PDF at a time, in order.
import type { ExportDocument } from './types'
import type { RenderedPdf } from './pdf-render'
import type { WorkerReply } from './pdf.worker'

/** preview: the dialog's live preview (only the newest one matters); save: the file the user asked for. */
export type JobKind = 'preview' | 'save'

interface Job {
  id: number
  kind: JobKind
  doc: ExportDocument
  onProgress?: (fraction: number) => void
  resolve: (r: RenderedPdf) => void
  reject: (e: Error) => void
}

/** Builds a PDF on this thread (unit tests; the build leaves the default out, so pdfmake ships only in the worker). */
type LocalRender = (doc: ExportDocument, onProgress?: (fraction: number) => void) => Promise<RenderedPdf>

const defaultLocal: LocalRender = (doc, onProgress) =>
  import.meta.env.MODE === 'test'
    ? import('./pdf-render').then((m) => m.renderPdf(doc, onProgress))
    : Promise.reject(new Error('This browser cannot build PDFs (no Web Workers). Use a current Chrome, Edge or Firefox.'))

export class PdfMaker {
  private worker: Worker | null = null
  private seq = 0
  private queue: Job[] = []
  private running: Job | null = null
  private disposed = false

  /** `local`: how to build without a worker (tests pass their own); `useWorker: false` never starts one. */
  constructor(
    private readonly local: LocalRender = defaultLocal,
    private readonly useWorker = true,
  ) {}

  /** Builds the PDF. Requests run one at a time, in order; a cancelled one rejects with an AbortError. */
  render(doc: ExportDocument, onProgress?: (fraction: number) => void, kind: JobKind = 'preview'): Promise<RenderedPdf> {
    return new Promise((resolve, reject) => {
      if (this.disposed) {
        reject(new DOMException('Closed', 'AbortError'))
        return
      }
      this.queue.push({ id: ++this.seq, kind, doc, onProgress, resolve, reject })
      this.next()
    })
  }

  /** Drops waiting previews (never a waiting save, never the running job): only the newest preview matters. */
  dropQueued(): void {
    const keep: Job[] = []
    for (const j of this.queue.splice(0)) {
      if (j.kind === 'save') keep.push(j)
      else j.reject(new DOMException('Replaced by a newer preview', 'AbortError'))
    }
    this.queue.push(...keep)
  }

  dispose(): void {
    this.disposed = true
    for (const j of this.queue.splice(0)) j.reject(new DOMException('Closed', 'AbortError'))
    this.running?.reject(new DOMException('Closed', 'AbortError'))
    this.running = null
    this.worker?.terminate()
    this.worker = null
  }

  private next(): void {
    if (this.running || this.disposed) return
    const job = this.queue.shift()
    if (!job) return
    this.running = job
    const done = () => {
      if (this.running === job) this.running = null
      this.next()
    }
    const w = this.useWorker ? this.getWorker() : null
    if (!w) {
      const local = this.local(job.doc, job.onProgress)
      local.then(job.resolve, (e: unknown) => job.reject(e instanceof Error ? e : new Error(String(e)))).finally(done)
      return
    }
    const onMessage = (e: MessageEvent<WorkerReply>) => {
      const m = e.data
      if (m.id !== job.id) return
      if (m.type === 'progress') {
        job.onProgress?.(m.value)
        return
      }
      w.removeEventListener('message', onMessage)
      w.removeEventListener('error', onError)
      if (m.type === 'done') job.resolve({ bytes: m.bytes, pages: m.pages })
      else job.reject(new Error(m.message))
      done()
    }
    const onError = (e: ErrorEvent) => {
      w.removeEventListener('message', onMessage)
      w.removeEventListener('error', onError)
      // A worker that failed to start or crashed: the next request starts a fresh one.
      this.worker?.terminate()
      this.worker = null
      job.reject(new Error(e.message || 'The PDF could not be built'))
      done()
    }
    w.addEventListener('message', onMessage)
    w.addEventListener('error', onError)
    w.postMessage({ id: job.id, doc: job.doc })
  }

  private getWorker(): Worker | null {
    if (this.worker) return this.worker
    if (typeof Worker === 'undefined') return null
    try {
      this.worker = new Worker(new URL('./pdf.worker.ts', import.meta.url), { type: 'module' })
    } catch {
      this.worker = null
    }
    return this.worker
  }
}

/** Saves bytes as a file (a normal browser download). */
export function saveFile(bytes: Uint8Array, fileName: string, type = 'application/pdf'): void {
  const blob = new Blob([bytes as BlobPart], { type })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = fileName
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
  // Some browsers start the download after the click returns: free the memory a little later.
  setTimeout(() => URL.revokeObjectURL(url), 30_000)
}
