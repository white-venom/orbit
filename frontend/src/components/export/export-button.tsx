// "Export PDF": one button for every page's header. The dialog, the page's export spec, pdfmake and pdf.js load only
// when it is clicked, so pages stay as light as before.
import { lazy, Suspense, useState } from 'react'
import { FileDown } from 'lucide-react'
import type { ExportPage } from '@/lib/export/registry'
import type { PageParams } from '@/lib/export/types'
import { pageFilters } from '@/lib/export/page-filters'
import { Button } from '@/components/ui/button'

const ExportDialog = lazy(() => import('./export-dialog').then((m) => ({ default: m.ExportDialog })))

/**
 * `page`: which export (lib/export/registry.ts). `params`: the page's context and current filters (a device id, the
 * search text, the branch...). Filters kept inside the page's parts come from useExportFilters. The dialog starts on
 * the values of the moment it opens; they can be changed there.
 */
export function ExportButton({ page, params, size = 'md' }: { page: ExportPage; params?: PageParams; size?: 'sm' | 'md' }) {
  const [opened, setOpened] = useState<PageParams | null>(null)
  return (
    <>
      <Button
        size={size}
        icon={<FileDown />}
        onClick={() => setOpened({ ...pageFilters(page), ...(params ?? {}) })}
        aria-haspopup="dialog"
        data-testid="export-button"
      >
        Export PDF
      </Button>
      {opened ? (
        <Suspense fallback={null}>
          <ExportDialog page={page} params={opened} onClose={() => setOpened(null)} />
        </Suspense>
      ) : null}
    </>
  )
}
