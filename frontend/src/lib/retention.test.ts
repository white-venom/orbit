import { describe, expect, it } from 'vitest'
import { changedDays, daysError, daysInWords, type RetentionKind } from './retention'

const kind = (key: string, days: number, min = 30): RetentionKind => ({
  key,
  label: key,
  help: '',
  days,
  default_days: days,
  min_days: min,
  max_days: 3650,
})

describe('data kept helpers', () => {
  it('accepts only whole days within the limits', () => {
    const audit = kind('audit', 730, 365)
    expect(daysError('730', audit)).toBeNull()
    expect(daysError(' 365 ', audit)).toBeNull()
    for (const bad of ['364', '3651', '', '90.5', '-400', 'abc', '1e3']) {
      expect(daysError(bad, audit), bad).toBe('A whole number from 365 to 3650')
    }
  })

  it('sends only the changed kinds, nothing while a value is wrong', () => {
    const kinds = [kind('logons', 365), kind('jobs', 180)]
    expect(changedDays(kinds, { logons: '365', jobs: '180' })).toEqual({})
    expect(changedDays(kinds, { logons: '90', jobs: '180' })).toEqual({ logons: 90 })
    expect(changedDays(kinds, { logons: '90' })).toEqual({ logons: 90 }) // a missing field keeps its value
    expect(changedDays(kinds, { logons: '20', jobs: '200' })).toBeNull()
  })

  it('says the days in words', () => {
    expect(daysInWords(365)).toBe('1 year')
    expect(daysInWords(730)).toBe('2 years')
    expect(daysInWords(400)).toBe('about 13 months')
    expect(daysInWords(180)).toBe('about 6 months')
    expect(daysInWords(30)).toBe('about 1 month')
    expect(daysInWords(900)).toBe('about 2.5 years')
    expect(daysInWords(0)).toBe('')
  })
})
