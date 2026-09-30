import { describe, expect, it } from 'vitest'
import {
  confirmLabel,
  confirmTitle,
  daysLabel,
  describeAction,
  emptySchedule,
  nextRunLabel,
  outcomeOf,
  runSummary,
  scheduleWhen,
  showsPowerMenu,
  targetSummary,
  validateSchedule,
  warnChoices,
  warnLabel,
  warnMessage,
  type PowerJob,
  type PowerJobTarget,
} from './power'

function job(targets: Partial<PowerJobTarget>[], extra: Partial<PowerJob> = {}): PowerJob {
  const counts = { queued: 0, waiting: 0, running: 0, ok: 0, failed: 0, refused: 0, skipped: 0, cancelled: 0, expired: 0, total: 0 }
  const full = targets.map((t, i) => ({
    id: i + 1,
    device_id: 10 + i,
    hostname: `PC${i}`,
    branch_name: null,
    room_name: null,
    status: 'queued' as const,
    reason: null,
    output: null,
    exit_code: null,
    attempts: 0,
    started_at: null,
    finished_at: null,
    ...t,
  }))
  for (const t of full) {
    counts[t.status] += 1
    counts.total += 1
  }
  return {
    id: 7,
    kind: 'power.restart',
    title: 'Restart PC0',
    status: 'queued',
    forced: false,
    created_by: 'admin',
    created_at: '2026-09-30T10:00:00Z',
    started_at: null,
    finished_at: null,
    expires_at: null,
    schedule_id: null,
    params: {},
    counts,
    targets: full,
    ...extra,
  }
}

describe('power menu', () => {
  it('shows on approved agent PCs and servers, never on view-only servers or agentless PCs', () => {
    expect(showsPowerMenu({ type: 'pc', discovered_by: 'agent', view_only: false, state: 'approved' })).toBe(true)
    expect(showsPowerMenu({ type: 'rdp_server', discovered_by: 'agent', view_only: true, state: 'approved' })).toBe(false)
    expect(showsPowerMenu({ type: 'rdp_client', discovered_by: 'rdp', view_only: false, state: 'approved' })).toBe(false)
    expect(showsPowerMenu({ type: 'switch', discovered_by: 'manual', view_only: false, state: 'approved' })).toBe(false)
    expect(showsPowerMenu({ type: 'pc', discovered_by: 'agent', view_only: false, state: 'pending' })).toBe(false)
  })

  it('names the action and the device, with the warning in the button', () => {
    expect(confirmTitle('restart', 'HO-R1-PC01')).toBe('Restart HO-R1-PC01?')
    expect(confirmTitle('sleep', 'HO-R1-PC01')).toBe('Put HO-R1-PC01 to sleep?')
    expect(confirmTitle('cancel', 'X')).toBe('Stop the pending restart or shutdown on X?')
    expect(confirmLabel('restart', 5)).toBe('Restart in 5 min')
    expect(confirmLabel('shutdown', 0)).toBe('Shut down now')
    expect(confirmLabel('wake', 5)).toBe('Send wake-up')
  })

  it('quotes the message Windows shows, and says when there is no warning', () => {
    expect(warnMessage('restart', 5)).toBe('IT will restart this PC in 5 minutes. Save your work.')
    expect(warnMessage('shutdown', 1)).toBe('IT will shut down this PC in 1 minute. Save your work.')
    expect(describeAction('restart', 5)).toContain('5-minute countdown')
    expect(describeAction('shutdown', 0)).toBe('The PC shuts down at once, without a warning. Unsaved work is lost.')
  })

  it('offers the warning choices with the default in them', () => {
    expect(warnChoices(5)).toEqual([0, 1, 2, 5, 10, 15, 30])
    expect(warnChoices(3)).toEqual([0, 1, 2, 3, 5, 10, 15, 30])
    expect(warnLabel(0)).toBe('No warning (at once)')
    expect(warnLabel(1)).toBe('1 minute')
    expect(warnLabel(10)).toBe('10 minutes')
  })

  it('reads the outcome of a one-device job', () => {
    expect(outcomeOf(job([{}]), 'restart', 'PC0')).toEqual({ kind: 'started', message: 'Restart of PC0 started' })
    expect(outcomeOf(job([{}], { forced: true }), 'shutdown', 'PC0')).toEqual({
      kind: 'started',
      message: 'Shutdown of PC0 started (forced)',
    })
    expect(outcomeOf(job([{ status: 'refused', reason: '3 users are logged in (RDP server)' }]), 'restart', 'S1')).toEqual({
      kind: 'refused',
      reason: '3 users are logged in (RDP server)',
    })
    expect(outcomeOf(job([{ status: 'skipped', reason: 'The PC is off' }]), 'shutdown', 'PC0')).toEqual({
      kind: 'skipped',
      reason: 'The PC is off',
    })
  })
})

describe('power schedules', () => {
  it('says the days in short words', () => {
    expect(daysLabel(['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'])).toBe('Every day')
    expect(daysLabel(['fri', 'mon', 'tue', 'wed', 'thu'])).toBe('Mon–Fri')
    expect(daysLabel(['mon', 'tue', 'wed', 'thu', 'fri', 'sat'])).toBe('Mon–Sat')
    expect(daysLabel(['sun', 'sat'])).toBe('Weekends')
    expect(daysLabel(['fri', 'mon', 'wed'])).toBe('Mon, Wed, Fri')
    expect(scheduleWhen({ days: ['sat'], time_ist: '09:30' })).toBe('Sat at 09:30')
  })

  it('sums up the targets and exclusions', () => {
    const one = { id: 1, name: 'Branch 1' }
    expect(targetSummary({ target: 'all', targets: [], excludes: [] })).toBe('All PCs and servers')
    expect(targetSummary({ target: 'branches', targets: [one, { id: 2, name: 'Branch 2' }], excludes: [] })).toBe(
      'Branch 1, Branch 2',
    )
    expect(
      targetSummary({
        target: 'rooms',
        targets: [one, { id: 2, name: 'b' }, { id: 3, name: 'c' }],
        excludes: [{ id: 9, name: 'PC9' }],
      }),
    ).toBe('3 rooms (1 excluded)')
  })

  it('shows paused schedules and the next run in India time', () => {
    expect(nextRunLabel({ enabled: false, next_run_at: '2026-09-30T15:30:00Z' })).toBe('Paused')
    expect(nextRunLabel({ enabled: true, next_run_at: '2026-09-30T15:30:00Z' })).toBe('30 Sep 2026, 21:00')
    expect(nextRunLabel({ enabled: true, next_run_at: null })).toBe('Not planned')
  })

  it('checks the form before sending it', () => {
    const v = emptySchedule(5)
    expect(v.days).toEqual(['mon', 'tue', 'wed', 'thu', 'fri'])
    expect(validateSchedule(v)).toEqual({ name: 'Give the schedule a name', target_ids: 'Pick at least one room' })
    expect(validateSchedule({ ...v, name: 'Evening', target: 'all', time_ist: '9:00', days: [] })).toEqual({
      time_ist: 'Use a 24-hour time, e.g. 21:00',
      days: 'Pick at least one day',
    })
    expect(validateSchedule({ ...v, name: 'Evening', target: 'devices', target_ids: [4] })).toEqual({})
  })

  it('sums up a run in one line', () => {
    const j = job([{}, { status: 'ok' }, { status: 'refused' }, { status: 'skipped' }, { status: 'skipped' }])
    expect(runSummary(j)).toBe('2 switching, 1 refused, 2 skipped')
  })
})
