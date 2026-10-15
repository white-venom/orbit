import { describe, expect, it } from 'vitest'
import { canOfferHelperUpdate } from '@/lib/helper-features'

describe('canOfferHelperUpdate', () => {
  it('needs a super admin and a newer release', () => {
    expect(canOfferHelperUpdate(true, '0.2.2', '0.6.0')).toBe(true)
    expect(canOfferHelperUpdate(false, '0.2.2', '0.6.0')).toBe(false)
    expect(canOfferHelperUpdate(true, '0.6.0', '0.6.0')).toBe(false)
    expect(canOfferHelperUpdate(true, '0.2.2', null)).toBe(false)
  })
})
