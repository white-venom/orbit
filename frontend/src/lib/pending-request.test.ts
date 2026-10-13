import { describe, expect, it } from 'vitest'
import { hasChanges, requestChanges, requestForm, requestedPlace, requestSourceText } from './pending-request'
import { isRequestedRoom } from './setup'
import { requestedRoomText } from './pending'
import type { DeviceSummary, PendingRequest } from './types'

const req = (over: Partial<PendingRequest> = {}): PendingRequest => ({
  source: 'setup',
  sent_at: '2026-10-13T05:18:00Z',
  hostname: 'DESKTOP-NEW01',
  notes: 'Near the entrance',
  branch_id: 1,
  branch_name: 'Head Office',
  room_id: 4,
  room_name: 'Sales',
  ...over,
})

const pc = (over: Partial<DeviceSummary> = {}): DeviceSummary =>
  ({
    id: 7,
    hostname: 'DESKTOP-NEW01',
    type: 'pc',
    state: 'pending',
    alias: 'Front desk',
    assigned_user: 'Neha Verma',
    department: null,
    asset_tag: 'HO-AST-0999',
    category: { id: 3, name: 'Accounts', color: 'blue', market_hours_guard: false },
    setup_request: req(),
    ...over,
  }) as DeviceSummary

describe('pending request (T6)', () => {
  it('fills the form from what the PC sent', () => {
    expect(requestForm(pc())).toEqual({
      alias: 'Front desk',
      assigned_user: 'Neha Verma',
      department: '',
      asset_tag: 'HO-AST-0999',
      notes: 'Near the entrance',
      room: '4',
      category: '3',
    })
    expect(requestForm(pc({ setup_request: null, category: null }))).toMatchObject({ notes: '', room: '', category: '' })
  })

  it('sends only what changed; empty clears; a room is never cleared', () => {
    const d = pc()
    expect(hasChanges(requestChanges(d, requestForm(d)))).toBe(false)
    const f = { ...requestForm(d), alias: '  Reception 1 ', assigned_user: '', notes: 'Desk by the door', room: '9', category: '' }
    expect(requestChanges(d, f)).toEqual({
      alias: 'Reception 1',
      assigned_user: null,
      notes: 'Desk by the door',
      room_id: 9,
      category_id: null,
    })
    expect(requestChanges(d, { ...requestForm(d), room: '' })).toEqual({})
    expect(requestChanges(d, { ...requestForm(d), alias: 'Front desk ' })).toEqual({})
  })

  it('says where the request came from and the room it asked for', () => {
    expect(requestSourceText(req())).toMatch(/^From Orbit Setup, /)
    expect(requestSourceText(req({ source: 'pc' }))).toMatch(/^Changed on the PC, /)
    expect(requestSourceText(req({ source: 'admin' }))).toMatch(/^Room chosen by IT · asked /)
    expect(requestSourceText(null)).toBeNull()
    expect(requestedPlace(req())).toBe('Head Office → Sales')
    expect(requestedPlace(req({ room_name: null, room_id: null }))).toBe('Head Office')
    expect(requestedPlace(null)).toBeNull()
  })

  it('treats a room chosen by IT like a requested room', () => {
    const d = { suggested_room_id: 4, placement_note: 'Chosen by IT: Head Office → Sales' }
    expect(isRequestedRoom(d)).toBe(true)
    expect(requestedRoomText(d)).toBe('Head Office → Sales')
  })
})
