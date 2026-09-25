import { describe, expect, it } from 'vitest'
import { DASH } from './format'
import { LOGON_EVENT_KINDS, logonEventStatus, logonRangeStart, logonTypeLabel } from './logons'

describe('login history helpers', () => {
  it('maps every event to a status with a text label', () => {
    expect(LOGON_EVENT_KINDS).toEqual(['logon', 'logoff', 'failed', 'lock', 'unlock'])
    for (const k of LOGON_EVENT_KINDS) expect(logonEventStatus[k].label.length).toBeGreaterThan(0)
    expect(logonEventStatus.failed).toEqual({ kind: 'crit', label: 'Failed logon' })
    expect(logonEventStatus.logon.kind).toBe('info')
    expect(logonEventStatus.lock.kind).toBe('unknown')
    expect(logonEventStatus.unlock.kind).toBe('unknown')
  })

  it('labels logon types in plain English', () => {
    expect(logonTypeLabel({ logon_type: 2, logon_type_label: null })).toBe('Console')
    expect(logonTypeLabel({ logon_type: 7, logon_type_label: null })).toBe('Unlock')
    expect(logonTypeLabel({ logon_type: 10, logon_type_label: null })).toBe('Remote Desktop')
    expect(logonTypeLabel({ logon_type: 11, logon_type_label: null })).toBe('Cached')
    expect(logonTypeLabel({ logon_type: 3, logon_type_label: null })).toBe('Type 3')
    expect(logonTypeLabel({ logon_type: null, logon_type_label: null })).toBe(DASH)
    expect(logonTypeLabel({ logon_type: 10, logon_type_label: 'Remote Desktop' })).toBe('Remote Desktop')
  })

  it('computes quick range starts in India time', () => {
    const now = Date.parse('2026-09-25T10:00:00Z') // 15:30 IST
    expect(logonRangeStart('today', now)).toBe('2026-09-24T18:30:00Z')
    expect(logonRangeStart('7d', now)).toBe('2026-09-18T10:00:00Z')
    expect(logonRangeStart('30d', now)).toBe('2026-08-26T10:00:00Z')
    // 01:00 IST on the 26th is still "today" = the 26th.
    expect(logonRangeStart('today', Date.parse('2026-09-25T19:30:00Z'))).toBe('2026-09-25T18:30:00Z')
  })
})
