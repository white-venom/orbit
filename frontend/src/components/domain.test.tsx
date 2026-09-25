import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { NoAgentBadge } from './domain'
import { TooltipProvider } from './ui/tooltip'
import { isRdpOnly, noAgentStatus } from '@/lib/status'

describe('agentless RDP clients', () => {
  it('detects PCs known only from RDP session data', () => {
    expect(isRdpOnly({ discovered_by: 'rdp' })).toBe(true)
    expect(isRdpOnly({ discovered_by: 'agent' })).toBe(false)
    expect(isRdpOnly({ discovered_by: 'scan' })).toBe(false)
    expect(isRdpOnly({})).toBe(false)
  })

  it('shows the "No agent" badge as an info kind with a text label', () => {
    expect(noAgentStatus.kind).toBe('info')
    render(
      <TooltipProvider>
        <NoAgentBadge />
      </TooltipProvider>,
    )
    expect(screen.getByText('No agent · seen via RDP')).toBeInTheDocument()
  })
})
