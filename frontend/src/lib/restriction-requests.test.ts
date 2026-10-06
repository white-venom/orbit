import { describe, expect, it } from 'vitest'
import { approveChoices, expiresText, outcomeText, requestStateView, type UsbRequest } from './restriction-requests'

const base: UsbRequest = {
  id: 1,
  device_id: 7,
  hostname: 'HO-R2-PC07',
  alias: null,
  branch_name: 'Head Office',
  room_name: 'Sales',
  username: 'pankaj',
  reason: "Copy the client's KYC scans",
  minutes: 60,
  state: 'pending',
  created_at: '2026-10-05T09:00:00Z',
  expires_at: '2026-10-05T10:00:00Z',
  decided_by: null,
  decided_at: null,
  note: null,
  unlock_id: null,
  until: null,
  active: false,
  can_decide: true,
}

describe('USB access requests', () => {
  it('offers the asked time first-class, within the unlock limit', () => {
    expect(approveChoices(60, 240).map((c) => c.minutes)).toEqual([15, 30, 60, 120, 240])
    expect(approveChoices(60, 240).find((c) => c.minutes === 60)?.label).toBe('1 hour (asked)')
    expect(approveChoices(240, 60).map((c) => c.minutes)).toEqual([15, 30, 60])
  })

  it('says when a waiting request expires', () => {
    const now = Date.parse('2026-10-05T09:48:30Z')
    expect(expiresText(base.expires_at, now)).toBe('Expires in 12 min')
    expect(expiresText(base.expires_at, Date.parse('2026-10-05T10:00:01Z'))).toBe('Expired')
  })

  it('puts the outcome in words', () => {
    const t = (ts: string) => ts.slice(11, 16)
    expect(outcomeText({ ...base, state: 'approved', decided_by: 'admin', until: '2026-10-05T10:30:00Z', active: true }, t)).toBe(
      'Unlocked until 10:30 by admin',
    )
    expect(outcomeText({ ...base, state: 'declined', decided_by: 'admin', note: 'Ask your manager' }, t)).toBe(
      'Declined by admin: Ask your manager',
    )
    expect(outcomeText({ ...base, state: 'expired' }, t)).toBe('Nobody answered within an hour')
    expect(requestStateView.pending.label).toBe('Waiting for IT')
  })
})
