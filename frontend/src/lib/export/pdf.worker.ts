// The PDF worker: builds export PDFs off the main thread (pdfmake and its fonts load only here, when Export opens).
import { renderPdf } from './pdf-render'
import type { ExportDocument } from './types'

export type WorkerRequest = { id: number; doc: ExportDocument }
export type WorkerReply =
  | { id: number; type: 'progress'; value: number }
  | { id: number; type: 'done'; bytes: Uint8Array; pages: number }
  | { id: number; type: 'error'; message: string }

const scope = self as unknown as {
  onmessage: ((e: MessageEvent<WorkerRequest>) => void) | null
  postMessage: (msg: WorkerReply, transfer?: Transferable[]) => void
}

scope.onmessage = (e) => {
  const { id, doc } = e.data
  renderPdf(doc, (value) => scope.postMessage({ id, type: 'progress', value }))
    .then(({ bytes, pages }) => scope.postMessage({ id, type: 'done', bytes, pages }, [bytes.buffer as ArrayBuffer]))
    .catch((err: unknown) => scope.postMessage({ id, type: 'error', message: err instanceof Error ? err.message : String(err) }))
}
