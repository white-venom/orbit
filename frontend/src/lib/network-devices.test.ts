import { describe, expect, it } from 'vitest'
import { hasProblems, modelLine, onlineView, portsLine, uplinkLabel } from './network-devices'

describe('network devices helpers', () => {
  it('labels the online state with text', () => {
    expect(onlineView('online').label).toBe('Up')
    expect(onlineView('offline')).toEqual({ kind: 'crit', label: 'Down' })
    expect(onlineView('unknown').kind).toBe('unknown')
  })
  it('joins model and firmware', () => {
    expect(modelLine('FortiGate 40F', '7.2.5')).toBe('FortiGate 40F · v7.2.5')
    expect(modelLine(null, 'v1.0')).toBe('v1.0')
    expect(modelLine(null, null)).toBeNull()
  })
  it('formats ports and uplink load', () => {
    expect(portsLine(18, 24)).toBe('18 / 24 ports up')
    expect(uplinkLabel(null, String)).toBeNull()
    expect(uplinkLabel({ port: 'GE24', bps: 5, pct: 20.4 }, (b) => `${b}b`)).toBe('GE24 5b (20%)')
    expect(uplinkLabel({ port: 'GE1', bps: 5, pct: null }, (b) => `${b}b`)).toBe('GE1 5b')
  })
  it('flags problems', () => {
    const base = { switches_up: 1, switches_down: 0, routers_up: 1, routers_down: 0, ports_with_errors: 0, unmanaged: 0 }
    expect(hasProblems(base)).toBe(false)
    expect(hasProblems({ ...base, ports_with_errors: 2 })).toBe(true)
  })
})
