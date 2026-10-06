import { describe, expect, it } from 'vitest'
import { detailEntries, detailLabel, detailText, groupRules, isMuted, type AlertItem, type AlertRule } from './alerts'

describe('alert detail', () => {
  it('formats values as short text', () => {
    expect(detailText(null)).toBe('—')
    expect(detailText(['a', 'b'])).toBe('a, b')
    expect(detailText(true)).toBe('yes')
    expect(detailText(42)).toBe('42')
    expect(detailLabel('size_bytes')).toBe('Size bytes')
  })

  it('drops empty entries', () => {
    expect(detailEntries({ name: 'Pen', serial: '', x: null, list: [] })).toEqual([['Name', 'Pen']])
  })
})

describe('alert helpers', () => {
  it('knows when an alert is muted', () => {
    const a = { muted_until: new Date(Date.now() + 60_000).toISOString() } as AlertItem
    expect(isMuted(a)).toBe(true)
    expect(isMuted({ muted_until: null } as AlertItem)).toBe(false)
    expect(isMuted({ muted_until: '2020-01-01T00:00:00Z' } as AlertItem)).toBe(false)
  })

  it('groups rules in server order', () => {
    const r = (id: string, group: string) => ({ id, group }) as AlertRule
    const g = groupRules([r('a', 'USB'), r('b', 'PC'), r('c', 'USB')])
    expect(g.map(([k, v]) => [k, v.map((x) => x.id)])).toEqual([
      ['USB', ['a', 'c']],
      ['PC', ['b']],
    ])
  })
})
