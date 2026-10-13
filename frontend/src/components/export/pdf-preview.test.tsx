import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { PdfPreview, PREVIEW_UNAVAILABLE } from './pdf-preview'

describe('PdfPreview', () => {
  it('says the preview is not available (and that Download still works) when pdf.js cannot open the file', async () => {
    render(<PdfPreview bytes={new Uint8Array([1, 2, 3, 4])} landscape={false} />)
    expect(await screen.findByText(PREVIEW_UNAVAILABLE, {}, { timeout: 15_000 })).toBeInTheDocument()
    expect(screen.getByTestId('export-preview-unavailable')).toHaveAttribute('role', 'status')
  }, 20_000)
})
