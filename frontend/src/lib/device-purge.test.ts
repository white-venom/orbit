import { describe, expect, it } from 'vitest'
import { canPurge, purgeConfirmed, purgedRowCount } from './device-purge'

describe('device purge', () => {
  it('only a super admin on a retired device', () => {
    expect(canPurge({ state: 'retired' }, true)).toBe(true)
    expect(canPurge({ state: 'retired' }, false)).toBe(false)
    expect(canPurge({ state: 'approved' }, true)).toBe(false)
  })

  it('needs the exact hostname', () => {
    expect(purgeConfirmed('OLD-PC', 'OLD-PC')).toBe(true)
    expect(purgeConfirmed(' OLD-PC ', 'OLD-PC')).toBe(true)
    expect(purgeConfirmed('old-pc', 'OLD-PC')).toBe(false)
    expect(purgeConfirmed('', 'OLD-PC')).toBe(false)
  })

  it('counts removed rows without the device row or cleared links', () => {
    expect(
      purgedRowCount({ deleted: { devices: 1, screenshots: 3, events: 2, 'lines.check_device_id (cleared)': 1 } }),
    ).toBe(5)
  })
})
