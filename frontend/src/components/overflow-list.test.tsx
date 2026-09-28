import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { OverflowList } from './overflow-list'

const apps = ['chrome', 'Code', 'msedge', 'Tally', 'EXCEL', 'notepad', 'explorer', 'Teams'].map((label, i) => ({
  key: label,
  label,
  detail: `CPU ${8 - i}%`,
}))

function open(trigger: HTMLElement) {
  // Radix opens on pointerdown + click in a browser; a plain click is enough in jsdom.
  act(() => {
    fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' })
    fireEvent.click(trigger)
  })
}

describe('OverflowList', () => {
  afterEach(cleanup)

  it('shows the first three and a "+5" button, not a hover-only tooltip', () => {
    render(<OverflowList items={apps} noun={['app', 'apps']} />)
    const btn = screen.getByRole('button')
    expect(btn).toHaveTextContent('chrome, Code, msedge')
    expect(btn).toHaveTextContent('+5')
    // Screen readers hear what the button does.
    expect(btn).toHaveAccessibleName(/show all 8 apps/i)
  })

  it('opens a list of every item with its details on click, and closes with Esc', () => {
    render(<OverflowList items={apps} noun={['app', 'apps']} title="Top apps of sujeet" />)
    open(screen.getByRole('button'))
    const pop = screen.getByRole('dialog', { name: 'Top apps of sujeet' })
    const rows = within(pop).getAllByRole('listitem')
    expect(rows).toHaveLength(8)
    expect(rows[3]).toHaveTextContent('Tally')
    expect(rows[3]).toHaveTextContent('CPU 5%')
    act(() => {
      fireEvent.keyDown(pop, { key: 'Escape' })
    })
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('keeps clicks and Enter inside it from reaching a clickable table row', () => {
    const onRow = vi.fn()
    render(
      <table>
        <tbody>
          <tr onClick={onRow} onKeyDown={onRow}>
            <td>
              <OverflowList items={apps} noun={['app', 'apps']} />
            </td>
          </tr>
        </tbody>
      </table>,
    )
    const btn = screen.getByRole('button')
    fireEvent.keyDown(btn, { key: 'Enter' })
    open(btn)
    fireEvent.click(within(screen.getByRole('dialog')).getAllByRole('listitem')[0])
    expect(onRow).not.toHaveBeenCalled()
  })

  it('is plain text when nothing is hidden and there are no details', () => {
    render(<OverflowList items={apps.slice(0, 2).map(({ key, label }) => ({ key, label }))} noun={['app', 'apps']} />)
    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.getByText('chrome, Code')).toBeInTheDocument()
  })

  it('with shown={0} the count itself is the button', () => {
    render(<OverflowList items={apps.slice(0, 5)} shown={0} noun={['right', 'rights']} />)
    expect(screen.getByRole('button', { name: '5 rights' })).toBeInTheDocument()
  })

  it('shows the empty text for an empty list', () => {
    render(<OverflowList items={[]} noun={['app', 'apps']} empty="None reported" />)
    expect(screen.getByText('None reported')).toBeInTheDocument()
    expect(screen.queryByRole('button')).toBeNull()
  })
})
