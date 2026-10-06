import { describe, expect, it } from 'vitest'
import { matchesPending, pendingSearchText, requestedRoomText } from './pending'
import type { DeviceSummary } from './types'

const pc = (over: Partial<DeviceSummary> = {}): DeviceSummary =>
  ({
    id: 1,
    hostname: 'DESKTOP-EGCKPSS',
    serial: 'ABC123',
    type: 'pc',
    state: 'pending',
    primary_ip: '192.168.5.101',
    os_name: 'Windows 11 Pro',
    logged_in_user: 'DESKTOP-EGCKPSS\\Pankaj',
    alias: 'Accounts desk 2',
    assigned_user: 'Pankaj',
    department: 'Accounts',
    placement_note: 'Requested in Orbit Setup: Head office → Lab (test PCs)',
    ...over,
  }) as DeviceSummary

describe('pending search', () => {
  it('finds a PC by any word of its name, IP, user, details or requested room', () => {
    expect(matchesPending(pc(), '')).toBe(true)
    expect(matchesPending(pc(), 'egckpss')).toBe(true)
    expect(matchesPending(pc(), '192.168.5.10')).toBe(true)
    expect(matchesPending(pc(), 'pankaj accounts')).toBe(true)
    expect(matchesPending(pc(), 'LAB')).toBe(true)
    expect(matchesPending(pc(), 'pankaj sales')).toBe(false)
    expect(pendingSearchText(pc({ alias: null, department: null }))).not.toContain('null')
  })

  it('reads the room a PC asked for in Orbit Setup or on the PC', () => {
    expect(requestedRoomText(pc())).toBe('Head office → Lab (test PCs)')
    expect(requestedRoomText(pc({ placement_note: 'Chosen on the PC: Branch 1 → Dealing' }))).toBe('Branch 1 → Dealing')
    expect(requestedRoomText(pc({ placement_note: 'Its room as an RDP-connected PC' }))).toBeNull()
    expect(requestedRoomText(pc({ placement_note: null }))).toBeNull()
  })
})
