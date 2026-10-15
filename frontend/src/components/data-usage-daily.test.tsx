import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { DailyTable } from './data-usage'
import type { DayUsage } from '@/lib/data-usage'

function days(n: number): DayUsage[] {
  return Array.from({ length: n }, (_, i) => ({
    day: `2026-${String(Math.floor(i / 28) + 1).padStart(2, '0')}-${String((i % 28) + 1).padStart(2, '0')}`,
    rx_bytes: i === 0 ? null : 1_000_000 * i,
    tx_bytes: 500_000,
  }))
}

describe('DailyTable', () => {
  beforeEach(() => window.localStorage.clear())
  afterEach(cleanup)

  it('lists every day of a 30-day range on one page and has the rows and view controls', () => {
    render(<DailyTable days={days(30)} />)
    expect(screen.getByRole('table', { name: 'Data used per day' }).querySelectorAll('tbody tr')).toHaveLength(30)
    expect(screen.getByLabelText('Rows per page')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Cards/ })).toBeInTheDocument()
  })

  it('pages a long range and switches to cards', () => {
    render(<DailyTable days={days(120)} />)
    expect(screen.getByRole('table', { name: 'Data used per day' }).querySelectorAll('tbody tr')).toHaveLength(100)
    fireEvent.click(screen.getByRole('button', { name: 'Next page' }))
    expect(screen.getByRole('table', { name: 'Data used per day' }).querySelectorAll('tbody tr')).toHaveLength(20)
    fireEvent.click(screen.getByRole('button', { name: /Cards/ }))
    expect(document.querySelectorAll('[data-card]').length).toBeGreaterThan(0)
  })
})


