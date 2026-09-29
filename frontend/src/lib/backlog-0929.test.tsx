// Phase 1 audit backlog (2026-09-29): "Retired" status, Windows-only rows, blank agent values, the network split,
// the banner and one label for "no client PC".
import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { Inbox } from 'lucide-react'
import { presentText } from './format'
import { deviceStatus, isKnownNonWindows, onlineStatus, retiredStatus } from './status'
import { AT_THE_MACHINE, noClientText } from './rdp-hosts'
import { PurposeSplit } from '@/components/purpose-split'
import { Banner } from '@/components/ui/feedback'

describe('device status', () => {
  it('says "Retired" (neutral) for a retired device, whatever its last online state', () => {
    expect(deviceStatus({ online: 'unknown', state: 'retired' })).toEqual({ kind: 'unknown', label: 'Retired' })
    expect(deviceStatus({ online: 'online', state: 'retired' })).toBe(retiredStatus)
  })
  it('keeps Online / Offline / Unknown for approved and pending devices', () => {
    expect(deviceStatus({ online: 'offline', state: 'approved' })).toBe(onlineStatus.offline)
    expect(deviceStatus({ online: 'online', state: 'pending' })).toBe(onlineStatus.online)
    expect(deviceStatus({ online: 'unknown' })).toBe(onlineStatus.unknown)
  })
})

describe('Windows-only rows', () => {
  it('leaves them out only for an OS that is known and not Windows', () => {
    expect(isKnownNonWindows('Ubuntu 24.04.3 LTS')).toBe(true)
    expect(isKnownNonWindows('Linux')).toBe(true)
    expect(isKnownNonWindows('Microsoft Windows 11 Pro')).toBe(false)
    expect(isKnownNonWindows('Windows Server 2022 Standard')).toBe(false)
    expect(isKnownNonWindows('')).toBe(false)
    expect(isKnownNonWindows('   ')).toBe(false)
    expect(isKnownNonWindows(null)).toBe(false)
  })
  it('treats an empty agent value as not reported', () => {
    expect(presentText('')).toBeNull()
    expect(presentText('  ')).toBeNull()
    expect(presentText(null)).toBeNull()
    expect(presentText(undefined)).toBeNull()
    expect(presentText(' 20348.2762 ')).toBe('20348.2762')
  })
})

describe('no client PC', () => {
  it('has one label everywhere', () => {
    expect(AT_THE_MACHINE).toBe('At the machine')
    expect(noClientText({ state: 'idle' })).toBe(AT_THE_MACHINE)
  })
})

describe('network split', () => {
  it('keeps each purpose apart from its amount, biggest first as given, and skips zero', () => {
    const { container } = render(
      <PurposeSplit
        purposes={[
          { purpose: 'unknown', rx_bytes: 30_000_000_000, tx_bytes: 6_700_000_000 },
          { purpose: 'trading', rx_bytes: 1_000_000_000, tx_bytes: 200_000_000 },
          { purpose: 'office', rx_bytes: 0, tx_bytes: 0 },
        ]}
      />,
    )
    const text = container.textContent ?? ''
    expect(text).toContain('Network purpose not set: 36.7 GB')
    expect(text).toContain(', Trading: 1.2 GB') // screen readers hear a pause between purposes
    expect(text).not.toContain('Office')
    expect(screen.getByText('36.7 GB').tagName).toBe('SPAN')
  })
  it('shows the empty value when nothing was used', () => {
    render(<PurposeSplit purposes={[{ purpose: 'office', rx_bytes: 0, tx_bytes: 0 }]} empty="—" />)
    expect(screen.getByText('—')).toBeInTheDocument()
  })
})

describe('banner', () => {
  it('says the state in words (never colour alone) and shows the action', () => {
    render(
      <Banner kind="warn" icon={<Inbox />} title="Waiting for approval" action={<button type="button">Approve</button>}>
        Not in the lists yet.
      </Banner>,
    )
    expect(screen.getByText('Waiting for approval.')).toBeInTheDocument()
    expect(screen.getByText(/Not in the lists yet\./)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeInTheDocument()
  })
})
