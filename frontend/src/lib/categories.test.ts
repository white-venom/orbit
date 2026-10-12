import { describe, expect, it } from 'vitest'
import { ApiError } from './api'
import {
  categoryChanges,
  categoryClasses,
  categoryText,
  DEFAULT_COLORS,
  inUseCount,
  moveId,
  readCategoryFilter,
  removesProtection,
  selectToCategoryId,
} from './categories'

const prot = { market_hours_guard: true }
const open = { market_hours_guard: false }

describe('category colours', () => {
  it('has classes for every slot and falls back to slate', () => {
    for (const c of DEFAULT_COLORS) expect(categoryClasses(c).pill).toContain(`cat-${c}`)
    expect(DEFAULT_COLORS).not.toContain('red')
    expect(categoryClasses('mauve')).toEqual(categoryClasses('slate'))
    expect(categoryClasses(null)).toEqual(categoryClasses('slate'))
  })
})

describe('protection', () => {
  it('only moving out of a protected category to an unprotected one or none removes it', () => {
    expect(removesProtection(prot, open)).toBe(true)
    expect(removesProtection(prot, null)).toBe(true)
    expect(removesProtection(prot, prot)).toBe(false)
    expect(removesProtection(open, null)).toBe(false)
    expect(removesProtection(null, open)).toBe(false)
    expect(removesProtection(null, prot)).toBe(false)
  })
})

describe('order and filter helpers', () => {
  it('moves an id one place and stops at the ends', () => {
    expect(moveId([1, 2, 3], 2, -1)).toEqual([2, 1, 3])
    expect(moveId([1, 2, 3], 2, 1)).toEqual([1, 3, 2])
    expect(moveId([1, 2, 3], 1, -1)).toEqual([1, 2, 3])
    expect(moveId([1, 2, 3], 3, 1)).toEqual([1, 2, 3])
    expect(moveId([1, 2, 3], 9, 1)).toEqual([1, 2, 3])
  })

  it('reads the URL filter', () => {
    expect(readCategoryFilter(null)).toBe('')
    expect(readCategoryFilter('0')).toBe('0')
    expect(readCategoryFilter('12')).toBe('12')
    expect(readCategoryFilter('x')).toBe('')
    expect(selectToCategoryId('')).toBeNull()
    expect(selectToCategoryId('4')).toBe(4)
  })

  it('writes the category in plain words', () => {
    expect(categoryText(null)).toBe('No category')
    expect(categoryText({ name: 'Dealer desk', market_hours_guard: true })).toBe('Dealer desk (protected)')
    expect(categoryText({ name: 'Office', market_hours_guard: false })).toBe('Office')
  })
})

describe('bulk approve', () => {
  const cat = (id: number) => ({ id, name: 'c', color: 'blue', market_hours_guard: false })
  it('sends only the rows the admin changed from what Setup sent', () => {
    const devices = [
      { id: 1, category: cat(5) },
      { id: 2, category: null },
      { id: 3, category: cat(5) },
      { id: 4 },
    ]
    expect(categoryChanges(devices, { 1: 5, 2: 7, 3: null, 4: null })).toEqual({ 2: 7, 3: null })
    expect(categoryChanges(devices, {})).toEqual({})
  })
})

describe('delete refusal', () => {
  it('reads how many devices are in the category', () => {
    expect(inUseCount(new ApiError(409, 'Category is used by 7 devices', 'category_in_use'))).toBe(7)
    expect(inUseCount(new ApiError(409, 'Built in', 'category_built_in'))).toBeNull()
    expect(inUseCount(new Error('x'))).toBeNull()
  })
})
