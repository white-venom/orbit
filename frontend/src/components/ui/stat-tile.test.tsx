import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { TooltipProvider } from './tooltip'
import { StatTile } from './stat-tile'

function renderTile(props: Parameters<typeof StatTile>[0]) {
  return render(
    <MemoryRouter>
      <TooltipProvider>
        <StatTile {...props} />
      </TooltipProvider>
    </MemoryRouter>,
  )
}

describe('StatTile', () => {
  afterEach(cleanup)

  it('is a link when the user can open the page', () => {
    renderTile({ label: 'Lines up', value: 4, of: 5, to: '/lines' })
    expect(screen.getByRole('link')).toHaveAttribute('href', '/lines')
  })

  it('explains why a tile does not open when the user lacks the right', () => {
    const reason = "You don't have access to internet lines. Ask a super admin to give you this right."
    renderTile({ label: 'Lines up', value: 4, of: 5, lockedReason: reason })
    expect(screen.queryByRole('link')).toBeNull()
    const tile = screen.getByLabelText(`Lines up. ${reason}`)
    expect(tile).toHaveAttribute('tabindex', '0')
    // The number is still shown.
    expect(tile).toHaveTextContent('4')
  })
})
