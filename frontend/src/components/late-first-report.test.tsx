// A Pending row with no first report for 15+ minutes (live 23 Oct 2026): the wait, and the likely reason.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { LateFirstReport } from './late-first-report'

afterEach(cleanup)

const late = {
  hostname: 'DESKTOP-3M2L8UG',
  placement_note: 'No report from this PC in 3 hours.',
  first_report_wait_minutes: 190,
  leftover_of_id: 551,
  leftover_of_name: 'DESKTOP-3M2L8UG',
}

describe('LateFirstReport', () => {
  it('names the approved device it is a leftover of, with a link and Remove', () => {
    const onRemove = vi.fn()
    render(
      <MemoryRouter>
        <LateFirstReport device={late} onRemove={onRemove} />
      </MemoryRouter>,
    )
    expect(screen.getByText('No report from this PC in 3 hours.')).toBeTruthy()
    expect(screen.getByText(/This looks like a leftover of/).textContent).toBe(
      'This looks like a leftover of DESKTOP-3M2L8UG (already approved): remove it.',
    )
    expect(screen.getByRole('link', { name: 'DESKTOP-3M2L8UG' }).getAttribute('href')).toBe('/devices/551')
    fireEvent.click(screen.getByRole('button', { name: 'Remove DESKTOP-3M2L8UG' }))
    expect(onRemove).toHaveBeenCalledOnce()
  })

  it('has no Remove button for a user who may not remove devices', () => {
    render(
      <MemoryRouter>
        <LateFirstReport device={late} />
      </MemoryRouter>,
    )
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('says to check Orbit Monitor when no approved device has the name', () => {
    render(
      <MemoryRouter>
        <LateFirstReport device={{ ...late, leftover_of_id: null, leftover_of_name: null }} onRemove={() => {}} />
      </MemoryRouter>,
    )
    expect(screen.getByText('Check that Orbit Monitor runs on the PC.')).toBeTruthy()
    expect(screen.queryByRole('button')).toBeNull()
  })
})
