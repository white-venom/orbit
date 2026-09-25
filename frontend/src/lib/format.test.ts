import { describe, expect, it } from 'vitest'
import { DASH, formatBps, formatBytesGb, formatDuration, formatPct, relativeTime } from './format'

describe('format helpers', () => {
  it('shows a dash for unknown values instead of zero', () => {
    expect(formatBps(null)).toBe(DASH)
    expect(formatPct(undefined)).toBe(DASH)
    expect(formatDuration(null)).toBe(DASH)
    expect(relativeTime(null)).toBe(DASH)
    expect(formatBytesGb(null)).toBe(DASH)
  })

  it('formats bit rates with SI units', () => {
    expect(formatBps(0)).toBe('0 bps')
    expect(formatBps(950)).toBe('950 bps')
    expect(formatBps(12_400_000)).toBe('12.4 Mbps')
    expect(formatBps(250_000_000)).toBe('250 Mbps')
    expect(formatBps(1_200_000_000)).toBe('1.2 Gbps')
  })

  it('formats durations compactly', () => {
    expect(formatDuration(42)).toBe('42s')
    expect(formatDuration(5 * 60)).toBe('5m')
    expect(formatDuration(3 * 3600 + 20 * 60)).toBe('3h 20m')
    expect(formatDuration(2 * 86400 + 5 * 3600)).toBe('2d 5h')
  })

  it('formats relative time', () => {
    const now = Date.parse('2026-09-25T10:00:00Z')
    expect(relativeTime('2026-09-25T09:59:55Z', now)).toBe('just now')
    expect(relativeTime('2026-09-25T09:59:30Z', now)).toBe('30s ago')
    expect(relativeTime('2026-09-25T09:45:00Z', now)).toBe('15m ago')
    expect(relativeTime('2026-09-25T07:00:00Z', now)).toBe('3h ago')
    expect(relativeTime('2026-09-22T10:00:00Z', now)).toBe('3d ago')
  })
})
