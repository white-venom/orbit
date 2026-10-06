import { describe, expect, it } from 'vitest'
import { niceTimeTicks } from './chart'

// The test runner's time zone is the PC's (India: UTC+05:30); the helper rounds in that zone, so build times locally.
const at = (h: number, m = 0, day = 5) => new Date(2026, 9, day, h, m).getTime()
const hm = (t: number) => {
  const d = new Date(t)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

describe('niceTimeTicks', () => {
  it('puts a day of data on round hours, not on odd times from the first point', () => {
    const ticks = niceTimeTicks(at(10, 16), at(19, 7)).map(hm)
    expect(ticks).toEqual(['12:00', '14:00', '16:00', '18:00'])
  })

  it('uses round minutes for an hour and midnights for a week, at most 6 ticks', () => {
    expect(niceTimeTicks(at(18, 7), at(19, 7)).map(hm)).toEqual(['18:15', '18:30', '18:45', '19:00'])
    const week = niceTimeTicks(at(10, 0, 1), at(10, 0, 8))
    expect(week.length).toBeLessThanOrEqual(6)
    expect(week.every((t) => hm(t) === '00:00')).toBe(true)
  })

  it('gives nothing for an empty or reversed range', () => {
    expect(niceTimeTicks(at(10), at(10))).toEqual([])
    expect(niceTimeTicks(at(11), at(10))).toEqual([])
  })
})
