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

  it('uses plain labels and hides ids, codes and bookkeeping', () => {
    const out = detailEntries({
      seen_room_id: 4,
      signals: ['role.trading_app'],
      _ev: [1, 2],
      size_bytes: 3 * 1024 ** 3,
      at: '2026-10-06T04:00:00Z',
    })
    expect(out).toEqual([
      ['Size', '3.0 GB'],
      ['At', '06 Oct 2026, 09:30'],
    ])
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
