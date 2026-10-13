// The page side of the PDF worker: one worker per open Export dialog, one PDF at a time, in order.
import type { ExportDocument } from './types'
import type { RenderedPdf } from './pdf-render'
import type { WorkerReply } from './pdf.worker'

interface Job {
  id: number
  doc: ExportDocument
  onProgress?: (fraction: number) => void
  resolve: (r: RenderedPdf) => void
  reject: (e: Error) => void
}

export class PdfMaker {
  private worker: Worker | null = null
  private seq = 0
  private queue: Job[] = []
  private running: Job | null = null
  private disposed = false

  /** Builds the PDF. Requests wait for the one before them; a cancelled one rejects with an AbortError. */
  render(doc: ExportDocument, onProgress?: (fraction: number) => void): Promise<RenderedPdf> {
    return new Promise((resolve, reject) => {
      this.queue.push({ id: ++this.seq, doc, onProgress, resolve, reject })
      this.next()
    })
  }

  /** Drops waiting requests (not the running one): only the newest preview matters. */
  dropQueued(): void {
    for (const j of this.queue.splice(0)) j.reject(new DOMException('Replaced by a newer preview', 'AbortError'))
  }

  dispose(): void {
    this.disposed = true
    this.dropQueued()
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
    const w = this.getWorker()
    if (!w) {
      // No workers: unit tests build on this thread (the build leaves this out, so pdfmake ships only in the worker).
      const local =
        import.meta.env.MODE === 'test'
          ? import('./pdf-render').then((m) => m.renderPdf(job.doc, job.onProgress))
          : Promise.reject(new Error('This browser cannot build PDFs (no Web Workers). Use a current Chrome, Edge or Firefox.'))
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
