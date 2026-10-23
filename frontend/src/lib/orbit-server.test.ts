// Request 148: the sizes and bar shares of the Overview's "Orbit server" card.
import { describe, expect, it } from 'vitest'
import { sizeText, usedShare } from './orbit-server'

describe('orbit server card helpers', () => {
  it('writes sizes in plain units', () => {
    expect(sizeText(1.9, 'GB')).toBe('1.9 GB')
    expect(sizeText(96, 'GB')).toBe('96 GB')
    expect(sizeText(21, 'MB')).toBe('21 MB')
    expect(sizeText(4.25, 'MB')).toBe('4.3 MB')
    expect(sizeText(1024, 'MB')).toBe('1.0 GB')
    expect(sizeText(182.4, 'GB')).toBe('182 GB')
  })

  it('keeps a bar between 0 and 100 %', () => {
    expect(usedShare(21, 96)).toBeCloseTo(21.875)
    expect(usedShare(null, 96)).toBe(0)
    expect(usedShare(5, 0)).toBe(0)
    expect(usedShare(150, 100)).toBe(100)
  })
})
