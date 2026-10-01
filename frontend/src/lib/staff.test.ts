import { describe, expect, it } from 'vitest'
import { groupRights, needsConfirmation, rightPhaseNote, staffChanges, type StaffForm } from './staff'
import type { User } from './types'

const ALL = { all: true, branch_ids: [], room_ids: [] }

function user(over: Partial<User> = {}): User {
  return {
    id: 7,
    username: 'ravi',
    full_name: 'Ravi Verma',
    designation: 'IT',
    role: 'staff',
    is_active: true,
    totp_enabled: false,
    must_change_password: false,
    permissions: ['devices.view', 'rdp.view'],
    scope: { all: false, branch_ids: [2, 1], room_ids: [] },
    last_login_at: null,
    created_at: '2026-09-28T00:00:00Z',
    ...over,
  }
}

function form(u: User, over: Partial<StaffForm> = {}): StaffForm {
  return {
    full_name: u.full_name,
    designation: u.designation,
    role: u.role,
    permissions: u.permissions,
    scope: u.scope,
    is_active: u.is_active,
    ...over,
  }
}

describe('staff edit changes', () => {
  it('sends nothing when nothing changed (order of rights and branches does not matter)', () => {
    const u = user()
    expect(staffChanges(u, form(u, { permissions: ['rdp.view', 'devices.view'], scope: { all: false, branch_ids: [1, 2], room_ids: [] } }))).toEqual({})
  })

  it('sends only the changed fields', () => {
    const u = user()
    expect(staffChanges(u, form(u, { designation: 'Branch IT', permissions: ['devices.view'] }))).toEqual({
      designation: 'Branch IT',
      permissions: ['devices.view'],
    })
    expect(staffChanges(u, form(u, { is_active: false }))).toEqual({ is_active: false })
  })

  it('never sends rights or access for a super admin', () => {
    const boss = user({ role: 'super_admin', permissions: ['devices.view', 'remote.control'], scope: ALL })
    expect(staffChanges(boss, form(boss, { full_name: 'Boss Two', permissions: [], scope: { ...ALL, all: false } }))).toEqual({
      full_name: 'Boss Two',
    })
  })

  it('demoting a super admin sends the chosen rights and access', () => {
    const boss = user({ role: 'super_admin', scope: ALL })
    expect(staffChanges(boss, form(boss, { role: 'staff' }))).toEqual({
      role: 'staff',
      permissions: ['devices.view', 'rdp.view'],
      scope: ALL,
    })
  })

  it('knows when the password will be asked', () => {
    const boss = user({ id: 2, role: 'super_admin' })
    expect(needsConfirmation(boss, 1, 'super_admin')).toBe(true) // another super admin
    expect(needsConfirmation(boss, 2, 'super_admin')).toBe(false) // yourself
    expect(needsConfirmation(user(), 1, 'super_admin')).toBe(true) // promoting
    expect(needsConfirmation(user(), 1, 'staff')).toBe(false)
    expect(needsConfirmation(null, 1, 'super_admin')).toBe(true) // a new super admin
    expect(needsConfirmation(null, 1, 'staff')).toBe(false)
  })

  it('groups rights in catalog order', () => {
    const cat = [
      { key: 'devices.view', group: 'Devices' },
      { key: 'remote.view', group: 'Remote' },
      { key: 'remote.control', group: 'Remote' },
      { key: 'scripts.run', group: 'Scripts and software' },
      { key: 'devices.manage', group: 'Devices' },
    ]
    expect(groupRights(cat).map(([g, items]) => [g, items.map((i) => i.key)])).toEqual([
      ['Devices', ['devices.view', 'devices.manage']],
      ['Remote', ['remote.view', 'remote.control']],
      ['Scripts and software', ['scripts.run']],
    ])
  })

  it('notes only the rights of phases not built yet', () => {
    expect(rightPhaseNote(1)).toBeUndefined()
    expect(rightPhaseNote(2)).toBeUndefined() // Phase 2 control is built: no "Available from phase 2"
    expect(rightPhaseNote(4)).toBe('Available from phase 4')
  })
})
