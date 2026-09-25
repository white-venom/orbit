import { describe, expect, it } from 'vitest'
import { bulkResultText, canEditBranches, importCounts, namingMatch, ownsBranch, roomLabel } from './locations'
import type { Branch, ImportRow } from './types'

const branches: Branch[] = [
  {
    id: 1,
    name: 'Head Office',
    code: 'HO',
    is_head_office: true,
    online: 0,
    total: 0,
    rooms: [{ id: 11, branch_id: 1, name: 'Accounts', code: 'R1', online: 0, total: 0 }],
  },
]

describe('locations helpers', () => {
  it('reads branch and room codes from a hostname', () => {
    expect(namingMatch('br1-r2-pc05')).toEqual({ branch: 'BR1', room: 'R2' })
    expect(namingMatch('RECEPTION')).toBeNull()
    expect(namingMatch('HO-PC1')).toBeNull()
  })

  it('checks scope for branch and room changes', () => {
    expect(canEditBranches({ all: true, branch_ids: [], room_ids: [] })).toBe(true)
    expect(canEditBranches({ all: false, branch_ids: [1], room_ids: [] })).toBe(false)
    expect(ownsBranch({ all: false, branch_ids: [1], room_ids: [] }, 1)).toBe(true)
    expect(ownsBranch({ all: false, branch_ids: [], room_ids: [11] }, 1)).toBe(false)
    expect(ownsBranch(undefined, 1)).toBe(false)
  })

  it('labels rooms', () => {
    expect(roomLabel(branches, 11)).toBe('Head Office → Accounts')
    expect(roomLabel(branches, null)).toBe('No room')
  })

  it('explains skipped devices in plain English', () => {
    const names = new Map([[5, 'HO-R1-PC05']])
    expect(bulkResultText('moved', 3, [], names)).toBe('3 devices moved')
    expect(bulkResultText('moved', 1, [{ id: 5, reason: 'no_change' }], names)).toBe(
      '1 device moved; 1 skipped: HO-R1-PC05 (already there)',
    )
    const many = [1, 2, 3, 4].map((id) => ({ id, reason: 'not_found' }))
    expect(bulkResultText('moved', 0, many, names)).toMatch(/4 skipped: #1 .*, #2 .* and 2 more$/)
  })

  it('counts import rows by action', () => {
    const row = (action: ImportRow['action']): ImportRow => ({
      line: 2,
      hostname: 'X',
      device_id: 1,
      action,
      from: null,
      to: null,
      type_change: null,
      notes_change: false,
      error: null,
    })
    expect(importCounts([row('move'), row('move'), row('error'), row('no_change')])).toEqual({
      move: 2,
      update: 0,
      no_change: 1,
      error: 1,
    })
  })
})
