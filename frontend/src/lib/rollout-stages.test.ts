// Request 118: the rollout dialog's suggested stage and its two test PCs.
import { describe, expect, it } from 'vitest'
import { newestManualIds, nextStage, nextStageOffer, suggestTestPcs, type PickableDevice } from './agent-updates'

describe('nextStageOffer (step B)', () => {
  const base = { kind: 'update' as const, automatic: false, devices_governed: 2, devices_updated: 2, devices_failed: 0 }
  it('offers the next stage once every device updated and none failed', () => {
    expect(nextStageOffer({ ...base, target: 'devices' })).toEqual({ label: 'Next: one room', ready: true, why: 'All 2 updated, none failed' })
    expect(nextStageOffer({ ...base, target: 'rooms' })?.label).toBe('Next: all devices')
  })
  it('waits while devices are still updating or one failed, and offers nothing after all devices', () => {
    expect(nextStageOffer({ ...base, target: 'devices', devices_updated: 1 })).toMatchObject({ ready: false, why: 'Waiting: 1 of 2 updated' })
    expect(nextStageOffer({ ...base, target: 'devices', devices_failed: 1 })?.ready).toBe(false)
    expect(nextStageOffer({ ...base, target: 'all' })).toBeNull()
    expect(nextStageOffer({ ...base, target: 'devices', automatic: true })).toBeNull()
  })
  it('only the newest manual update rollout of a version offers it', () => {
    const rows = [
      { id: 1, version: '0.7.0', kind: 'update' as const, automatic: false, platform: 'windows' as const, created_at: '2026-10-19T08:00:00Z' },
      { id: 2, version: '0.7.0', kind: 'update' as const, automatic: false, platform: 'windows' as const, created_at: '2026-10-19T09:00:00Z' },
      { id: 3, version: '0.7.0', kind: 'update' as const, automatic: true, platform: 'windows' as const, created_at: '2026-10-19T10:00:00Z' },
      { id: 4, version: '0.6.9', kind: 'update' as const, automatic: false, platform: 'windows' as const, created_at: '2026-10-18T09:00:00Z' },
    ]
    expect([...newestManualIds(rows)].sort()).toEqual([2, 4])
  })
})

const r = (target: 'devices' | 'rooms' | 'branches' | 'all', extra: Record<string, unknown> = {}) => ({
  version: '0.7.0',
  kind: 'update' as const,
  target,
  platform: 'windows' as const,
  automatic: false,
  ...extra,
})

describe('nextStage', () => {
  it('goes test PCs → one room → all from the earlier rollouts of the same version', () => {
    expect(nextStage([], '0.7.0', 'windows')).toBe(1)
    expect(nextStage([r('devices')], '0.7.0', 'windows')).toBe(2)
    expect(nextStage([r('devices'), r('rooms')], '0.7.0', 'windows')).toBe(3)
  })
  it('ignores other versions, rollbacks, automatic rollouts and the other platform', () => {
    const others = [
      r('rooms', { version: '0.6.9' }),
      r('rooms', { kind: 'rollback' }),
      r('rooms', { automatic: true }),
      r('rooms', { platform: 'linux' }),
    ]
    expect(nextStage(others, '0.7.0', 'windows')).toBe(1)
  })
})

describe('suggestTestPcs', () => {
  const pc = (id: number, hostname: string, room: string | null): PickableDevice => ({
    device_id: id,
    hostname,
    branch_name: 'HO',
    room_name: room,
  })
  it('prefers PCs in a lab or test room, then the first by name', () => {
    const list = [pc(1, 'ZED', 'Sales'), pc(2, 'ALPHA', 'Sales'), pc(3, 'MID', 'IT Lab')]
    expect(suggestTestPcs(list)).toEqual([3, 2])
    expect(suggestTestPcs([])).toEqual([])
  })
})
