// The outside door's small rules (lib/door.ts): the door's state in words, the block rule, the never-block list.
import { describe, expect, it } from 'vitest'
import { addressError, blockRuleText, deviceDoorText, doorView, minutesInWords, parseAddressList, type DeviceDoor, type DoorStatus } from './door'

const base: DoorStatus = {
  enabled: true,
  ready: true,
  ca: { fingerprint: 'ab'.repeat(32), not_after: '2046-10-14T00:00:00Z', subject: 'CN=Orbit outside door CA' },
  ca_error: null,
  guard: { seen_at: '2026-10-14T05:00:00Z', running: true, version: '1.0.0', up_seconds: 60, open: 2, accepted: 10, refused: 0, blocked_refused: 0, listen: '8444' },
  tunnels_open: 2,
  pcs_connected: 1,
  certificates: { active: 1, pcs: 1, used_7d: 1, revoked: 0, expiring_30d: 0 },
  refused_24h: 0,
  addresses_24h: 0,
  top_refused: [],
  blocked: [],
  never_block: [],
  rules: { block_after: 20, window_minutes: 10, block_steps_minutes: [15, 60, 360, 1440, 10080], cert_days: 90, renew_days: 30 },
  can_unblock: true,
  can_edit_never_block: true,
}

describe('doorView', () => {
  it('open while the guard reports', () => {
    const v = doorView(base)
    expect(v.kind).toBe('ok')
    expect(v.label).toBe('Open')
    expect(v.text).toMatch(/^Port 8444 answers only Orbit's programs/)
    expect(v.text).toMatch(/Never the dashboard/)
  })
  it('closed when the guard never reported or stopped', () => {
    expect(doorView({ ...base, guard: null })).toMatchObject({ kind: 'unknown', label: 'Closed' })
    const stale = doorView({ ...base, guard: { ...base.guard!, running: false } })
    expect(stale).toMatchObject({ kind: 'warn', label: 'Closed' })
    expect(stale.text).toMatch(/Office PCs are not affected/)
  })
  it('not ready without the CA', () => {
    const v = doorView({ ...base, ready: false, ca: null, ca_error: 'cannot read' })
    expect(v).toMatchObject({ kind: 'crit', label: 'Not ready' })
    expect(v.text).toContain('(cannot read)')
  })
})

describe('words', () => {
  it('minutes', () => {
    expect([15, 1, 60, 120, 360, 1440, 10080].map(minutesInWords)).toEqual([
      '15 minutes',
      '1 minute',
      '1 hour',
      '2 hours',
      '6 hours',
      '1 day',
      '7 days',
    ])
  })
  it('the block rule', () => {
    expect(blockRuleText(base.rules)).toBe(
      '20 refused attempts in 10 minutes block an address for 15 minutes, then 1 hour, 6 hours, 1 day, 7 days on repeats.',
    )
  })
  it('the device card line per state', () => {
    const d = (state: DeviceDoor['state']): DeviceDoor => ({
      enabled: true,
      state,
      blocked: state === 'revoked',
      blocked_at: null,
      blocked_by: null,
      blocked_reason: null,
      last_used_at: null,
      last_ip: null,
      tunnels_open: 0,
      certificates: [],
      can_revoke: true,
      can_allow: false,
    })
    expect(deviceDoorText(d('none'), 'LAPTOP-7')).toMatch(/^LAPTOP-7 has not used the outside door\. Revoke now stops it/)
    expect(deviceDoorText(d('active'), 'LAPTOP-7')).toMatch(/Revoke cuts it off at once/)
    expect(deviceDoorText(d('revoked'), 'LAPTOP-7')).toMatch(/until a super admin allows it again/)
  })
})

describe('never-block list', () => {
  it('splits on commas, spaces and new lines', () => {
    expect(parseAddressList(' 203.0.113.10,\n198.51.100.0/28  2001:db8::1 ')).toEqual(['203.0.113.10', '198.51.100.0/28', '2001:db8::1'])
    expect(parseAddressList('')).toEqual([])
  })
  it('checks each address roughly (the server checks for real)', () => {
    expect(addressError('203.0.113.10')).toBeNull()
    expect(addressError('198.51.100.0/28')).toBeNull()
    expect(addressError('2001:db8::/48')).toBeNull()
    expect(addressError('300.1.1.1')).toMatch(/not an address/)
    expect(addressError('office')).toMatch(/not an address/)
    expect(addressError('10.0.0.0/33')).toMatch(/not an address/)
  })
})
