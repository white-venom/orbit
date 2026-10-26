// Request 167: the numeric version compare, the PCs "Update all" starts, and the sequential run (stops on a
// "Confirm it's you" cancel or an auth error, skips a PC on hold, shows a refusal and goes on).
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from './api'
import { STEP_UP_CANCELLED } from './step-up'
import { compareVersions, lastResult, runUpdateAll, updatable, type BulkState, type OldHelperRow } from './old-helpers'
import { updateToLatestApi, type UpdatePlan, type UpdateResult } from './update-to-latest'

const row = (over: Partial<OldHelperRow> = {}): OldHelperRow => ({
  device_id: 1,
  hostname: 'PC1',
  user_name: null,
  current_version: '0.2.6',
  online: true,
  can_update: true,
  update_status: null,
  update_error: null,
  ...over,
})
const plan = (over: Partial<UpdatePlan> = {}): UpdatePlan => ({
  outdated: true,
  can_update: true,
  blocker: null,
  current_version: '0.2.6',
  target_version: '0.7.7',
  path: 'repair',
  market_hours: false,
  market_hours_note: null,
  held: null,
  warning_text: '',
  ...over,
})
const result = { started: true, message: 'Started.' } as UpdateResult

describe('old helpers lib', () => {
  it('compares versions by number', () => {
    expect(compareVersions('0.10.0', '0.9.9')).toBe(1)
    expect(compareVersions('0.7.7', '0.7.7')).toBe(0)
    expect(compareVersions('0.2.6', '0.7.3')).toBe(-1)
  })
  it('updates all only the PCs that are online and controllable', () => {
    const rows = [row({ device_id: 1 }), row({ device_id: 2, online: false }), row({ device_id: 3, can_update: false })]
    expect(updatable(rows).map((r) => r.device_id)).toEqual([1])
  })
  it('says the last update result in one line', () => {
    expect(lastResult({ update_status: null, update_error: null })).toBeNull()
    expect(lastResult({ update_status: 'failed', update_error: 'hash mismatch' })).toBe('Failed: hash mismatch')
    expect(lastResult({ update_status: 'updated', update_error: null })).toBe('Updated')
  })
})

describe('runUpdateAll', () => {
  beforeEach(() => vi.restoreAllMocks())
  function collect() {
    const seen: Record<number, BulkState> = {}
    return { seen, report: (id: number, s: BulkState) => void (seen[id] = s) }
  }

  it('runs one PC after another and reports each', async () => {
    const order: string[] = []
    vi.spyOn(updateToLatestApi, 'plan').mockImplementation(async (id) => (order.push(`plan${id}`), plan()))
    vi.spyOn(updateToLatestApi, 'run').mockImplementation(async (id) => (order.push(`run${id}`), result))
    const { seen, report } = collect()
    const r = await runUpdateAll([1, 2], report)
    expect(r.completed).toBe(true)
    expect(order).toEqual(['plan1', 'run1', 'plan2', 'run2'])
    expect(seen[1].kind).toBe('started')
    expect(seen[2].kind).toBe('started')
  })

  it('never updates a trading PC in market hours', async () => {
    vi.spyOn(updateToLatestApi, 'plan').mockImplementation(async (id) => (id === 1 ? plan({ market_hours: true }) : plan()))
    const run = vi.spyOn(updateToLatestApi, 'run').mockResolvedValue({} as never)
    const { seen, report } = collect()
    await runUpdateAll([1, 2], report)
    expect(seen[1]).toEqual({ kind: 'skipped', message: 'Trading PC, market open: it updates after the close' })
    expect(run).toHaveBeenCalledTimes(1)
    expect(run).toHaveBeenCalledWith(2, false)
  })

  it('skips a PC on hold, shows a refusal and goes on', async () => {
    vi.spyOn(updateToLatestApi, 'plan').mockImplementation(async (id) => (id === 1 ? plan({ held: 'held: audit' }) : plan()))
    vi.spyOn(updateToLatestApi, 'run').mockRejectedValue(new ApiError(429, 'Updated a moment ago', 'too_many_requests'))
    const { seen, report } = collect()
    const r = await runUpdateAll([1, 2, 3], report)
    expect(r.completed).toBe(true)
    expect(seen[1].kind).toBe('skipped')
    expect(seen[2]).toEqual({ kind: 'refused', message: 'Updated a moment ago' })
    expect(seen[3].kind).toBe('refused')
  })

  it('stops when "Confirm it\'s you" is cancelled', async () => {
    vi.spyOn(updateToLatestApi, 'plan').mockResolvedValue(plan())
    const run = vi.spyOn(updateToLatestApi, 'run').mockRejectedValue(new ApiError(403, 'Not done', STEP_UP_CANCELLED))
    const { seen, report } = collect()
    const r = await runUpdateAll([1, 2], report)
    expect(r.completed).toBe(false)
    expect(r.stopReason).toContain('Confirm it')
    expect(run).toHaveBeenCalledTimes(1)
    expect(seen[2]).toBeUndefined()
  })

  it('stops on an auth error and on a server failure it reports and goes on', async () => {
    vi.spyOn(updateToLatestApi, 'plan').mockResolvedValue(plan())
    vi.spyOn(updateToLatestApi, 'run').mockRejectedValueOnce(new ApiError(500, 'boom')).mockRejectedValueOnce(new ApiError(401, 'Signed out'))
    const { seen, report } = collect()
    const r = await runUpdateAll([1, 2, 3], report)
    expect(seen[1].kind).toBe('failed')
    expect(r.completed).toBe(false)
    expect(r.stopReason).toContain('Signed out')
    expect(seen[3]).toBeUndefined()
  })
})
