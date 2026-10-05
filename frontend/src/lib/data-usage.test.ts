import { describe, expect, it } from 'vitest'
import {
  chartRows,
  dayLabel,
  downUp,
  downUpLabel,
  formatAxisBytes,
  formatBytes,
  isShortPeriod,
  istDay,
  noCountersText,
  periodLabel,
  periodRanges,
  periodStart,
  purposeShort,
  purposeSplit,
  readDataSort,
  shortHistoryNote,
  siteDetail,
  siteLabel,
  totalBytes,
} from './data-usage'

describe('data usage formatting', () => {
  it('labels days with fixed month names ("Sep", never "Sept")', () => {
    expect(dayLabel('2026-09-28')).toBe('28 Sep 2026')
    expect(dayLabel('2026-09-28', true)).toBe('Mon, 28 Sep')
    expect(chartRows([{ day: '2026-09-01', rx_bytes: 1, tx_bytes: 2 }] as never)[0].label).toBe('01 Sep')
  })

  it('formats SI bytes and never shows 0 for unknown', () => {
    expect(formatBytes(null)).toBe('—')
    expect(formatBytes(undefined)).toBe('—')
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(950)).toBe('950 B')
    expect(formatBytes(80_000_000)).toBe('80.0 MB')
    expect(formatBytes(1_234_000_000)).toBe('1.2 GB')
    expect(formatBytes(512_000_000_000)).toBe('512 GB')
    expect(formatBytes(3_400_000_000_000)).toBe('3.4 TB')
    expect(formatAxisBytes(0)).toBe('0')
  })

  it('shows download first, then upload', () => {
    const t = { rx_bytes: 1_200_000_000, tx_bytes: 80_000_000 }
    expect(downUp(t)).toBe('↓ 1.2 GB ↑ 80.0 MB')
    expect(downUpLabel(t)).toBe('1.2 GB downloaded, 80.0 MB uploaded')
    expect(downUp(null)).toBe('—')
    expect(totalBytes(t)).toBe(1_280_000_000)
    expect(totalBytes(null)).toBeNull()
  })

  it('splits the total per network purpose, biggest first as given', () => {
    const split = purposeSplit([
      { purpose: 'trading', rx_bytes: 38e9, tx_bytes: 0 },
      { purpose: 'office', rx_bytes: 1e9, tx_bytes: 0.2e9 },
      { purpose: null, rx_bytes: 0, tx_bytes: 0 },
    ])
    expect(split).toBe('Trading 38.0 GB · Office 1.2 GB')
    expect(purposeShort('management')).toBe('Management')
    expect(purposeShort('internet')).toBe('Internet access')
    expect(purposeShort(null)).toBe('Other networks')
    expect(purposeShort('unknown')).toBe('Network purpose not set')
  })

  it('names special sites in plain words', () => {
    expect(siteLabel('(internal)')).toBe('Office network (internal)')
    expect(siteLabel('(other)')).toBe('Other sites')
    expect(siteLabel('example.com')).toBe('example.com')
    expect(siteDetail({ app: 'YouTube', category: 'Video/Audio' })).toBe('Video/Audio · YouTube')
    expect(siteDetail({ app: null, category: null })).toBeNull()
  })

  it('explains missing counters by device kind', () => {
    expect(noCountersText({ type: 'rdp_client', discovered_by: 'rdp' })).toMatch(/not installed/)
    expect(noCountersText({ type: 'switch', discovered_by: 'manual' })).toMatch(/not installed/)
    expect(noCountersText({ type: 'printer', discovered_by: 'agent' })).toMatch(/only on PCs and servers/)
    expect(noCountersText({ type: 'pc', discovered_by: 'agent' })).toMatch(/every 15 minutes/)
  })

  it('reads only the known sort preset', () => {
    expect(readDataSort('data_today')).toBe('data_today')
    expect(readDataSort('hostname')).toBe('')
    expect(readDataSort(null)).toBe('')
  })

  it('says "since" when a new PC has less history than the period (DESKTOP-1SN61KF, approved on 28 Sep)', () => {
    // 01:00 IST on the 29th is already the 29th in India.
    expect(istDay('2026-09-28T19:30:00Z')).toBe('2026-09-29')
    expect(istDay('2026-09-28T13:00:00Z')).toBe('2026-09-28')
    const today = '2026-09-28'
    expect(periodStart('7d', today)).toBe('2026-09-22')
    expect(periodStart('30d', today)).toBe('2026-08-30')
    // Data only since today: both periods are short.
    expect(periodLabel('7d', '2026-09-28', today)).toBe('Since 28 Sep')
    expect(periodLabel('30d', '2026-09-28', today)).toBe('Since 28 Sep')
    expect(shortHistoryNote('2026-09-28', today)).toBe(
      'Orbit has numbers for this device since 28 Sep 2026, so the 7 and 30 day totals cover only those days.',
    )
    // 12 days of history: a full week, but not a full month.
    expect(periodLabel('7d', '2026-09-16', today)).toBe('7 days')
    expect(periodLabel('30d', '2026-09-16', today)).toBe('Since 16 Sep')
    expect(shortHistoryNote('2026-09-16', today)).toMatch(/so the 30 day total covers only those days\.$/)
    // The first day of the period itself, older history, or no data: the plain labels.
    expect(isShortPeriod('7d', '2026-09-22', today)).toBe(false)
    expect(periodLabel('30d', '2026-08-01', today)).toBe('30 days')
    expect(periodLabel('30d', null, today)).toBe('30 days')
    expect(shortHistoryNote(null, today)).toBeNull()
    expect(shortHistoryNote('2026-08-30', today)).toBeNull()
  })

  it('shows one "Since" total, not two identical ones, under 7 days of history (QA B12)', () => {
    const today = '2026-10-04'
    expect(periodRanges('2026-10-01', today)).toEqual(['30d'])
    expect(periodRanges('2026-09-20', today)).toEqual(['7d', '30d'])
    expect(periodRanges(null, today)).toEqual(['7d', '30d'])
  })

  it('keeps days in order and nulls as gaps', () => {
    const rows = chartRows([
      { day: '2026-09-27', rx_bytes: null, tx_bytes: null },
      { day: '2026-09-28', rx_bytes: 5, tx_bytes: 1 },
    ])
    expect(rows.map((r) => [r.day, r.rx])).toEqual([
      ['2026-09-27', null],
      ['2026-09-28', 5],
    ])
    expect(rows[1].label).toMatch(/28/)
  })
})
