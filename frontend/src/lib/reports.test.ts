import { describe, expect, it } from 'vitest'
import {
  activeShare,
  appName,
  barWidths,
  complianceProblems,
  dayLabel,
  hoursText,
  istClock,
  istToday,
  periodLabel,
  periodOf,
  periodRange,
  rangeError,
  reportQuery,
  workHoursExcelUrl,
  type ComplianceDevice,
} from './reports'

// Wednesday 30 Sep 2026, 23:00 IST (17:30 UTC); the same IST day as late as 23:59.
const WED_NIGHT = Date.parse('2026-09-30T17:30:00Z')
// Thursday 1 Oct 2026, 00:30 IST: already the next day in India while it is still 30 Sep in UTC.
const THU_EARLY = Date.parse('2026-09-30T19:00:00Z')

describe('report periods (IST days)', () => {
  it('uses the India calendar day', () => {
    expect(istToday(WED_NIGHT)).toBe('2026-09-30')
    expect(istToday(THU_EARLY)).toBe('2026-10-01')
  })
  it('today, this week (from Monday) and this month (from the 1st)', () => {
    expect(periodRange('today', WED_NIGHT)).toEqual({ from: '2026-09-30', to: '2026-09-30' })
    expect(periodRange('week', WED_NIGHT)).toEqual({ from: '2026-09-28', to: '2026-09-30' })
    expect(periodRange('month', WED_NIGHT)).toEqual({ from: '2026-09-01', to: '2026-09-30' })
    expect(periodRange('month', THU_EARLY)).toEqual({ from: '2026-10-01', to: '2026-10-01' })
    // Sunday belongs to the week that started on Monday.
    expect(periodRange('week', Date.parse('2026-10-04T06:00:00Z'))).toEqual({ from: '2026-09-28', to: '2026-10-04' })
  })
  it('recognises a period, else custom', () => {
    expect(periodOf('2026-09-28', '2026-09-30', WED_NIGHT)).toBe('week')
    expect(periodOf('2026-09-30', '2026-09-30', WED_NIGHT)).toBe('today')
    expect(periodOf('2026-09-02', '2026-09-30', WED_NIGHT)).toBe('custom')
  })
  it('labels and checks a range', () => {
    expect(periodLabel('2026-09-30', '2026-09-30')).toBe('30 Sep 2026')
    expect(periodLabel('2026-09-28', '2026-09-30')).toBe('28 Sep – 30 Sep 2026')
    expect(periodLabel('2025-12-29', '2026-01-02')).toBe('29 Dec 2025 – 02 Jan 2026')
    expect(rangeError('2026-09-01', '2026-09-30')).toBeNull()
    expect(rangeError('2026-09-30', '2026-09-01')).toBe('The end date is before the start date')
    expect(rangeError('2025-01-01', '2026-09-30')).toBe('Pick at most 366 days')
    expect(rangeError('', '2026-09-30')).toBe('Pick a start and an end date')
  })
})

describe('report queries and links', () => {
  const f = { from: '2026-09-28', to: '2026-09-30', branchId: 2, roomId: null, username: ' ram ' }
  it('sends only the filters that are set', () => {
    expect(reportQuery(f)).toEqual({ from: '2026-09-28', to: '2026-09-30', branch_id: 2, username: 'ram' })
    expect(reportQuery({ ...f, branchId: null, username: '' })).toEqual({ from: '2026-09-28', to: '2026-09-30' })
  })
  it('builds the Excel link with the same filters', () => {
    expect(workHoursExcelUrl(f)).toBe('/api/reports/work-hours.xlsx?from=2026-09-28&to=2026-09-30&branch_id=2&username=ram')
  })
})

describe('formatting', () => {
  it('hours can pass 24', () => {
    expect(hoursText(0)).toBe('0m')
    expect(hoursText(45 * 60)).toBe('45m')
    expect(hoursText(7 * 3600 + 5 * 60)).toBe('7h 05m')
    expect(hoursText(30 * 3600)).toBe('30h 00m')
    expect(hoursText(null)).toBe('—')
  })
  it('times and days in India time', () => {
    expect(istClock('2026-09-30T03:30:00Z')).toBe('09:00')
    expect(istClock(null)).toBe('—')
    expect(dayLabel('2026-09-28')).toBe('Mon 28 Sep')
  })
  it('active share, app names and bar widths', () => {
    expect(activeShare(3600, 3600)).toBe(50)
    expect(activeShare(0, 0)).toBeNull()
    expect(appName({ app: 'excel', title: 'Microsoft Excel' })).toBe('Microsoft Excel')
    expect(appName({ app: 'odin', title: null })).toBe('odin')
    expect(barWidths([{ seconds: 200 }, { seconds: 100 }, { seconds: 1 }])).toEqual([100, 50, 1])
    expect(barWidths([{ seconds: 0 }])).toEqual([0])
  })
})

describe('compliance problems', () => {
  const base = {
    reporting: true,
    updates: { pending: 0, last_installed_at: null, state: 'up_to_date' },
    antivirus: { state: 'ok', name: 'Defender' },
    encryption: { state: 'on', volumes: [] },
    local_admins: { state: 'ok', count: 2, members: [] },
    screen_lock: { state: 'ok', minutes: 10 },
    firewall: { state: 'on', off_profiles: [], profiles: {} },
    risky_ports: [],
  }
  const dev = (id: number, over: Partial<ComplianceDevice>) => ({ ...base, id, ...over }) as unknown as ComplianceDevice
  it('puts each device in the tables of its problems only', () => {
    const p = complianceProblems([
      dev(1, {}),
      dev(2, { updates: { pending: 12, last_installed_at: null, state: 'overdue' }, reporting: false }),
      dev(3, { screen_lock: { state: 'long', minutes: 30 }, encryption: { state: 'off', volumes: [] } }),
      dev(4, { firewall: { state: 'off', off_profiles: ['public'], profiles: {} } }),
      dev(5, { encryption: { state: 'not_reported', volumes: [] }, local_admins: { state: 'too_many', count: 4, members: [] } }),
    ])
    expect(p.patches.map((d) => d.id)).toEqual([2])
    expect(p.notReporting.map((d) => d.id)).toEqual([2])
    expect(p.encryption.map((d) => d.id)).toEqual([3])
    expect(p.lockFirewall.map((d) => d.id)).toEqual([3, 4])
    expect(p.admins.map((d) => d.id)).toEqual([5])
    expect(p.antivirus).toEqual([])
  })
})
