import { describe, expect, it } from 'vitest'
import { attentionCount, diskStateLabel, diskStatusKind, diskSummary, type Disk } from './disk-health'

const disk = (over: Partial<Disk>): Disk =>
  ({
    model: 'Samsung SSD 870 EVO',
    serial: 'S1',
    size_gb: 465.7,
    media: 'ssd',
    health: 'healthy',
    state: 'ok',
    temperature_c: null,
    wear_pct: null,
    power_on_hours: null,
    reasons: [],
    ...over,
  })

describe('disk health helpers', () => {
  it('summarises a disk as model, size and media', () => {
    expect(diskSummary(disk({}))).toBe('Samsung SSD 870 EVO · 466 GB · SSD')
    expect(diskSummary(disk({ model: null, media: 'unknown' }))).toBe('466 GB')
  })

  it('maps states to badge kinds and labels', () => {
    expect(diskStatusKind.critical).toBe('crit')
    expect(diskStatusKind.warning).toBe('warn')
    expect(diskStatusKind.ok).toBe('ok')
    expect(diskStatusKind.unknown).toBe('unknown')
    expect(diskStateLabel.critical).toMatch(/attention/i)
  })

  it('counts devices needing attention', () => {
    expect(attentionCount({ devices: 10, warning: 2, critical: 1, needs_agent: 3 })).toBe(3)
  })
})
