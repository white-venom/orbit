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

  it('links each non-zero part to the list behind it, and hides grey zero parts', () => {
    renderTile({
      label: 'Systems up',
      value: 140,
      of: 150,
      to: '/devices',
      parts: [
        { kind: 'crit', label: 'offline', value: 7, to: '/devices?online=offline' },
        { kind: 'unknown', label: 'unknown', value: 0, to: '/devices?online=unknown' },
        { kind: 'warn', label: 'stale', value: 0, to: '/x' },
      ],
    })
    expect(screen.getByRole('link', { name: '7 offline' })).toHaveAttribute('href', '/devices?online=offline')
    expect(screen.getByRole('link', { name: /Systems up/ })).toHaveAttribute('href', '/devices')
    // "0 unknown" is noise and is left out; "0 stale" stays as plain text (good news is news).
    expect(screen.queryByText('0 unknown')).toBeNull()
    expect(screen.getByText('0 stale').tagName).toBe('SPAN')
  })

  it('explains "0 of 0" with the empty hint', () => {
    renderTile({ label: 'Internet lines up', value: 0, of: 0, to: '/lines', emptyHint: 'No internet lines added yet', parts: [] })
    expect(screen.getByText('No internet lines added yet')).toBeInTheDocument()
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
