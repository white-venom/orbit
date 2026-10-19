// Request 118: the rollout dialog's suggested stage and its two test PCs.
import { describe, expect, it } from 'vitest'
import { nextStage, suggestTestPcs, type PickableDevice } from './agent-updates'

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
