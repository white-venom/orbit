import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { StatTile } from './stat-tile'

function renderTile(props: Parameters<typeof StatTile>[0]) {
  return render(
    <MemoryRouter>
      <StatTile {...props} />
    </MemoryRouter>,
  )
}

describe('StatTile', () => {
  afterEach(cleanup)

  it('is a link when the user can open the page', () => {
    renderTile({ label: 'Lines up', value: 4, of: 5, to: '/lines' })
    expect(screen.getByRole('link')).toHaveAttribute('href', '/lines')
  })

  it('is lightly greyed out and not a link when the user lacks the right', () => {
    const { container } = renderTile({ label: 'Lines up', value: 4, of: 5, locked: true })
    expect(screen.queryByRole('link')).toBeNull()
    const tile = container.querySelector('[data-locked="true"]')
    expect(tile).not.toBeNull()
    expect(tile).toHaveClass('bg-surface-2')
    // The number is still shown.
    expect(tile).toHaveTextContent('4')
  })
})
