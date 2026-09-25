import { describe, expect, it } from 'vitest'
import type { Branch, DeviceSummary } from './types'
import { canServeBranch, matchesServesFilter, onlyMultiBranch, pickableBranches, servesLabel, serversOfBranch } from './serves'

const dev = (over: Partial<DeviceSummary>): DeviceSummary =>
  ({ id: 1, hostname: 'HO-SR-RDP01', type: 'rdp_server', serves_branch_id: null, ...over }) as DeviceSummary

const branch = (id: number): Branch => ({ id, name: `Branch ${id}`, code: `BR${id}`, is_head_office: false, rooms: [], online: 0, total: 0 })

describe('serves helpers', () => {
  it('only servers can serve a branch', () => {
    expect(canServeBranch({ type: 'rdp_server' })).toBe(true)
    expect(canServeBranch({ type: 'server' })).toBe(true)
    expect(canServeBranch({ type: 'pc' })).toBe(false)
  })

  it('labels the branch and default room', () => {
    expect(servesLabel({ serves_branch_name: null, serves_room_name: null })).toBeNull()
    expect(servesLabel({ serves_branch_name: 'Branch 1', serves_room_name: null })).toBe('Branch 1')
    expect(servesLabel({ serves_branch_name: 'Branch 1', serves_room_name: 'Billing' })).toBe('Branch 1 → Billing')
  })

  it('lists and filters servers by the branch they serve', () => {
    const list = [
      dev({ id: 2, hostname: 'B', serves_branch_id: 1 }),
      dev({ id: 3, hostname: 'A', serves_branch_id: 1 }),
      dev({ id: 4, hostname: 'C', serves_branch_id: 2 }),
      dev({ id: 5, hostname: 'D' }),
    ]
    expect(serversOfBranch(list, 1).map((s) => s.hostname)).toEqual(['A', 'B'])
    expect(list.filter((s) => matchesServesFilter(s, '')).length).toBe(4)
    expect(list.filter((s) => matchesServesFilter(s, '2')).map((s) => s.id)).toEqual([4])
    expect(list.filter((s) => matchesServesFilter(s, 'none')).map((s) => s.id)).toEqual([5])
  })

  it('offers only branches fully in scope', () => {
    const all = [branch(1), branch(2)]
    expect(pickableBranches(all, { all: true, branch_ids: [], room_ids: [] }).length).toBe(2)
    expect(pickableBranches(all, { all: false, branch_ids: [2], room_ids: [5] }).map((b) => b.id)).toEqual([2])
    expect(pickableBranches(all, undefined)).toEqual([])
  })

  it('filters PCs that use servers of several branches', () => {
    const items = [{ rdp_multi_branch: true }, { rdp_multi_branch: false }, {}]
    expect(onlyMultiBranch(items, false).length).toBe(3)
    expect(onlyMultiBranch(items, true).length).toBe(1)
  })
})
