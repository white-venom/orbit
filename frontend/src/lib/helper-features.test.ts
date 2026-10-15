import { describe, expect, it } from 'vitest'
import { DEVICE_SORT_OPTIONS, helperVersionSortKey, isOutdatedDevice } from './agent-updates'
import { antivirusStatus, activationStatus } from './device-columns'
import { firstUnmetFeature, helperNeededText, helperTooOld } from './helper-features'

describe('helper-features', () => {
  it('names the first version only for an older helper', () => {
    expect(helperTooOld('pc_hardware', '0.2.2')).toBe('0.2.4')
    expect(helperTooOld('pc_hardware', '0.2.4')).toBeNull()
    expect(helperTooOld('restrictions', '0.10.0')).toBeNull()
    expect(helperTooOld('restrictions', null)).toBeNull()
    expect(helperTooOld('restrictions', 'weird')).toBeNull()
  })
  it('picks the newest unmet requirement', () => {
    expect(firstUnmetFeature(['windows_activation', 'security_status'], '0.2.0')).toBe('security_status')
    expect(firstUnmetFeature(['windows_activation', 'security_status'], '0.2.6')).toBeNull()
  })
  it('words the note', () => {
    expect(helperNeededText('pc_hardware', '0.2.2')).toBe('Needs PC Helper 0.2.4 or newer — this PC runs 0.2.2')
  })
})

describe('agent updates: outdated and version sort', () => {
  it('flags only versions older than the newest release', () => {
    expect(isOutdatedDevice({ current_version: '0.5.9' }, '0.6.0')).toBe(true)
    expect(isOutdatedDevice({ current_version: '0.6.0' }, '0.6.0')).toBe(false)
    expect(isOutdatedDevice({ current_version: null }, '0.6.0')).toBe(false)
    expect(isOutdatedDevice({ current_version: '0.2.6' }, null)).toBe(false)
  })
  it('sorts versions numerically', () => {
    const vs = ['0.10.0', '0.9.0', '0.2.6']
    expect(vs.sort((a, b) => helperVersionSortKey(a)!.localeCompare(helperVersionSortKey(b)!))).toEqual(['0.2.6', '0.9.0', '0.10.0'])
    expect(helperVersionSortKey(null)).toBeNull()
    expect(DEVICE_SORT_OPTIONS.map((o) => o.value)).toContain('outdated')
  })
})

describe('status labels name their subject', () => {
  it('antivirus and activation', () => {
    expect(antivirusStatus.outdated.label).toBe('Antivirus outdated')
    expect(activationStatus.unknown.label).toBe("Activation: can't check")
  })
})
