import { describe, expect, it } from 'vitest'
import { jobFacts, jobKindLabel, KIND_FILTERS } from './jobs'
import { statusTiles } from './security'
import type { SecurityFleet } from './types'
import { filterUpdateDevices, marketText, runSummary, type UpdateDevice } from './windows-updates'

const dev = (id: number, over: Partial<UpdateDevice> = {}): UpdateDevice => ({
  id,
  hostname: `HO-R1-PC0${id}`,
  alias: null,
  type: 'pc',
  branch_id: 1,
  branch_name: 'Head Office',
  room_id: 1,
  room_name: 'Accounts',
  pending: 2,
  last_installed_at: null,
  state: 'pending',
  linked: true,
  online: true,
  trading: false,
  refusal: null,
  ...over,
})

describe('Windows updates page', () => {
  it('filters PCs', () => {
    const items = [
      dev(1),
      dev(2, { state: 'up_to_date', pending: 0 }),
      dev(3, { state: 'overdue', room_id: 2, room_name: 'Dealing', alias: 'Dealer desk' }),
    ]
    const f = { branchId: null, roomId: null, search: '', onlyPending: true }
    expect(filterUpdateDevices(items, f).map((d) => d.id)).toEqual([1, 3])
    expect(filterUpdateDevices(items, { ...f, onlyPending: false }).map((d) => d.id)).toEqual([1, 2, 3])
    expect(filterUpdateDevices(items, { ...f, roomId: 2 }).map((d) => d.id)).toEqual([3])
    expect(filterUpdateDevices(items, { ...f, search: 'dealer' }).map((d) => d.id)).toEqual([3])
  })
  it('explains the market and the run', () => {
    expect(marketText({ open: true, segments: ['MCX'], until: '23:30' })).toBe('Market open now (MCX until 23:30)')
    expect(marketText({ open: false, segments: [], until: null })).toBeNull()
    expect(runSummary({ count: 0, scope: 'all', restartAfter: false, refused: 0, force: false })).toBe('Pick the PCs to update.')
    expect(runSummary({ count: 3, scope: 'security', restartAfter: false, refused: 1, force: false })).toBe(
      'Installs security updates on 3 PCs as SYSTEM, no restart. 1 trading PC is refused while the market is open.',
    )
    expect(runSummary({ count: 1, scope: 'all', restartAfter: true, refused: 1, force: true })).toContain(
      'then restart where Windows needs it',
    )
  })
})

describe('job labels for the new kinds', () => {
  it('names the kinds and shows their facts', () => {
    expect(jobKindLabel('message')).toBe('Message')
    expect(jobKindLabel('windows.update')).toBe('Windows updates')
    expect(KIND_FILTERS.map((k) => k.value)).toContain('windows.update')
    expect(jobFacts({ kind: 'message', params: { text: 'Hi', minutes: 5 } })).toEqual([
      ['Message', 'Hi'],
      ['Shown for', '5 min (or until the user clicks OK)'],
    ])
    expect(jobFacts({ kind: 'windows.update', params: { scope: 'security', restart_after: true } })).toEqual([
      ['Updates', 'Security, critical and antivirus definition updates'],
      ['Restart after install', 'Yes, through the power rules'],
    ])
    expect(jobFacts({ kind: 'power.restart', params: { after_update_job: 12 } })).toEqual([
      ['Restart after the Windows updates of', 'Job #12'],
    ])
  })
})

describe('security status tiles', () => {
  const base = {
    as_of: '2026-09-30T06:00:00Z',
    totals: { devices: 10, with_issues: 0, critical: 0, warning: 0 },
    antivirus: { ok: 10, off: 0, outdated: 0, unknown: 0 },
    updates: { up_to_date: 10, pending: 0, unknown: 0 },
    risky_ports: [],
    issues: [],
  } satisfies SecurityFleet
  it('is null for an older backend', () => {
    expect(statusTiles(base)).toBeNull()
  })
  it('keeps "could not read" and "not reported" apart', () => {
    const t = statusTiles({
      ...base,
      encryption: { encrypted: 5, not_encrypted: 2, unknown: 1, not_reported: 2 },
      screen_lock: { ok: 4, off: 1, long: 2, unknown: 0, not_reported: 3, max_minutes: 15 },
      firewall: { on: 7, off: 1, unknown: 0, not_reported: 2 },
      local_admins: { ok: 6, too_many: 1, unknown: 1, not_reported: 2, limit: 2 },
    })
    expect(t?.encryption).toEqual({ bad: 2, good: 5, unknown: 1, notReported: 2 })
    expect(t?.screenLock).toMatchObject({ bad: 3, off: 1, long: 2, notReported: 3, maxMinutes: 15 })
    expect(t?.admins).toMatchObject({ bad: 1, limit: 2, unknown: 1 })
  })
})
