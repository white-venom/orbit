import { describe, expect, it } from 'vitest'
import { antivirusListStatus, antivirusListText, readAvRiskFilter, specsSortKey } from './device-columns'

describe('antivirus in the Devices list (request 161)', () => {
  it('says On, Off, Out of date', () => {
    expect(antivirusListStatus({ state: 'ok', risk: 'none' })).toEqual({ kind: 'ok', label: 'On' })
    expect(antivirusListStatus({ state: 'off' }).label).toBe('Off')
    expect(antivirusListStatus({ state: 'outdated' }).label).toBe('Out of date')
  })
  it('flags a third-party product that is on', () => {
    expect(antivirusListStatus({ state: 'ok', risk: 'may_block' })).toEqual({ kind: 'warn', label: 'May block Orbit' })
    expect(antivirusListText({ state: 'ok', name: 'Quick Heal Total Security', risk: 'may_block' })).toBe('Quick Heal Total Security: May block Orbit')
  })
  it('keeps the plain words when no product is known', () => {
    expect(antivirusListStatus({ state: 'none' }).label).toBe('No antivirus found')
    expect(antivirusListText({ state: 'not_reported', name: null })).toBe('Antivirus not reported')
  })
  it('reads the filter', () => {
    expect(readAvRiskFilter('may_block')).toBe('may_block')
    expect(readAvRiskFilter('x')).toBe('')
  })
})

describe('PC specs sort', () => {
  it('sorts by RAM, then the processor; unknown RAM has no key', () => {
    const a = specsSortKey({ ram_gb: 8, cpu: 'Intel(R) Core(TM) i5-10400 CPU @ 2.90GHz' })
    const b = specsSortKey({ ram_gb: 16, cpu: 'Intel(R) Core(TM) i3-9100' })
    const c = specsSortKey({ ram_gb: 8, cpu: 'Intel(R) Core(TM) i7-10700' })
    expect(a! < b!).toBe(true)
    expect(a! < c!).toBe(true)
    expect(specsSortKey({})).toBeNull()
  })
})
