// "Export PDF": one button for every page's header. The dialog, the page's export spec, pdfmake and pdf.js load only
// when it is clicked, so pages stay as light as before.
import { lazy, Suspense, useState } from 'react'
import { FileDown } from 'lucide-react'
import type { ExportPage } from '@/lib/export/registry'
import type { PageParams } from '@/lib/export/types'
import { Button } from '@/components/ui/button'

const ExportDialog = lazy(() => import('./export-dialog').then((m) => ({ default: m.ExportDialog })))

/**
 * `page`: which export (lib/export/registry.ts). `params`: the page's context and current filters (a device id, the
 * search text, the branch...): the dialog starts on them and they can be changed there.
 */
export function ExportButton({ page, params, size = 'md' }: { page: ExportPage; params?: PageParams; size?: 'sm' | 'md' }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <Button size={size} icon={<FileDown />} onClick={() => setOpen(true)} aria-haspopup="dialog" data-testid="export-button">
        Export PDF
      </Button>
      {open ? (
        <Suspense fallback={null}>
          <ExportDialog page={page} params={params ?? {}} onClose={() => setOpen(false)} />
        </Suspense>
      ) : null}
    </>
  )
}
