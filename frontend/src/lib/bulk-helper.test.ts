// Request 100: which PCs a bulk PC Helper update covers, and its progress.
import { describe, expect, it } from 'vitest'
import type { AgentDevice } from './agent-updates'
import { bulkTargets, progressCounts, runningVersions } from './bulk-helper'

const pc = (id: number, version: string | null, state: AgentDevice['state'] = 'no_rollout'): AgentDevice => ({
  device_id: id,
  hostname: `PC-${String(id).padStart(2, '0')}`,
  type: 'pc',
  branch_id: 1,
  branch_name: 'HO',
  room_id: 1,
  room_name: 'R1',
  current_version: version,
  target_version: null,
  state,
  error: null,
  rollout_id: null,
  last_check_at: null,
  last_report_at: null,
})

const all = [pc(3, '0.5.0'), pc(1, '0.6.0'), pc(2, '0.6.7'), pc(4, null), pc(5, 'odd')]

describe('bulkTargets', () => {
  it('outdated: every PC older than the newest, by name', () => {
    expect(bulkTargets(all, 'outdated', '0.6.7', null, []).map((d) => d.device_id)).toEqual([1, 3])
  })
  it('older than a version', () => {
    expect(bulkTargets(all, 'older_than', '0.6.7', '0.6.0', []).map((d) => d.device_id)).toEqual([3])
    expect(bulkTargets(all, 'older_than', '0.6.7', null, [])).toEqual([])
  })
  it('picked: only picked PCs that still need it', () => {
    expect(bulkTargets(all, 'picked', '0.6.7', null, [2, 3]).map((d) => d.device_id)).toEqual([3])
  })
  it('nothing without a release', () => {
    expect(bulkTargets(all, 'outdated', null, null, [])).toEqual([])
  })
})

describe('helpers', () => {
  it('running versions, newest first, real versions only', () => {
    expect(runningVersions(all)).toEqual(['0.6.7', '0.6.0', '0.5.0'])
  })
  it('progress counts', () => {
    const p = progressCounts([pc(1, '0.6.7', 'updated'), pc(2, null, 'updating'), pc(3, null, 'failed'), pc(4, null, 'pending')])
    expect(p).toEqual({ updated: 1, working: 1, failed: 1, waiting: 1 })
  })
})
