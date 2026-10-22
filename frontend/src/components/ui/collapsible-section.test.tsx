import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { readSectionOpen, writeSectionOpen } from '@/lib/sections'
import { CollapsibleSection } from './collapsible-section'

beforeEach(() => localStorage.clear())
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('CollapsibleSection', () => {
  it('starts closed, opens with the button, and remembers it', () => {
    const { unmount } = render(
      <CollapsibleSection id="t1" title="Linux devices" count={3}>
        <p>body</p>
      </CollapsibleSection>,
    )
    const btn = screen.getByRole('button', { name: /Linux devices/ })
    expect(btn).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('body')).toBeNull()
    expect(btn).toHaveTextContent('3 items')
    fireEvent.click(btn)
    expect(btn).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('body')).toBeInTheDocument()
    expect(readSectionOpen('t1', false)).toBe(true)
    unmount()
    render(
      <CollapsibleSection id="t1" title="Linux devices">
        <p>body</p>
      </CollapsibleSection>,
    )
    expect(screen.getByText('body')).toBeInTheDocument()
  })

  it('defaultOpen and attention open it until the person chooses', () => {
    render(
      <CollapsibleSection id="t2" title="Rollouts" defaultOpen>
        <p>rows</p>
      </CollapsibleSection>,
    )
    expect(screen.getByText('rows')).toBeInTheDocument()
    cleanup()
    render(
      <CollapsibleSection id="t3" title="Devices" attention>
        <p>failed device</p>
      </CollapsibleSection>,
    )
    expect(screen.getByText('failed device')).toBeInTheDocument()
    cleanup()
    writeSectionOpen('t3', false) // the person closed it earlier: that wins over "attention"
    render(
      <CollapsibleSection id="t3" title="Devices" attention>
        <p>failed device</p>
      </CollapsibleSection>,
    )
    expect(screen.queryByText('failed device')).toBeNull()
  })

  it('opens when attention arrives after the first render (data loads late)', () => {
    const { rerender } = render(
      <CollapsibleSection id="t6" title="Devices" attention={false}>
        <p>failed device</p>
      </CollapsibleSection>,
    )
    expect(screen.queryByText('failed device')).toBeNull()
    rerender(
      <CollapsibleSection id="t6" title="Devices" attention>
        <p>failed device</p>
      </CollapsibleSection>,
    )
    expect(screen.getByText('failed device')).toBeInTheDocument()
  })

  it('keeps actions visible while closed', () => {
    render(
      <CollapsibleSection id="t4" title="Releases" actions={<button type="button">Upload release</button>}>
        <p>table</p>
      </CollapsibleSection>,
    )
    expect(screen.getByRole('button', { name: 'Upload release' })).toBeInTheDocument()
    expect(screen.queryByText('table')).toBeNull()
  })

  it('works when storage is blocked', () => {
    vi.stubGlobal('localStorage', {
      getItem() {
        throw new Error('blocked')
      },
      setItem() {
        throw new Error('blocked')
      },
    })
    render(
      <CollapsibleSection id="t5" title="Rollouts" defaultOpen>
        <p>rows</p>
      </CollapsibleSection>,
    )
    expect(screen.getByText('rows')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Rollouts/ }))
    expect(screen.queryByText('rows')).toBeNull()
  })
})
