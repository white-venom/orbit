import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { StatusBadge, StatusText } from './status'
import { internetStatus, onlineStatus } from '@/lib/status'

describe('status components', () => {
  it('always renders a text label, never colour alone', () => {
    render(
      <>
        <StatusBadge status={onlineStatus.offline} />
        <StatusText status={internetStatus.lan_only} />
      </>,
    )
    expect(screen.getByText('Offline')).toBeInTheDocument()
    expect(screen.getByText('Sirf LAN')).toBeInTheDocument()
  })

  it('maps every API enum to a design-system kind', () => {
    expect(onlineStatus.online.kind).toBe('ok')
    expect(onlineStatus.offline.kind).toBe('crit')
    expect(internetStatus.lan_only.kind).toBe('warn')
    expect(internetStatus.unknown.kind).toBe('unknown')
  })
})
