import { describe, expect, it } from 'vitest'
import { EXPORT_SPECS, loadSpec, type ExportPage } from './registry'
import { defaultChoice } from './model'

// Every page's export is well formed: its page key, sections with unique keys and fields, filters with unique keys,
// and a default choice that prints something.
describe('every export spec', () => {
  for (const page of Object.keys(EXPORT_SPECS) as ExportPage[]) {
    it(page, async () => {
      const spec = await loadSpec(page)
      expect(spec.page).toBe(page)
      expect(spec.title.trim()).not.toBe('')
      expect(spec.sections.length, 'at least one section').toBeGreaterThan(0)
      const keys = spec.sections.map((s) => s.key)
      expect(new Set(keys).size, 'unique section keys').toBe(keys.length)
      for (const s of spec.sections) {
        expect(s.title.trim(), `${s.key} has a title`).not.toBe('')
        expect(s.fields.length, `${s.key} has fields`).toBeGreaterThan(0)
        const fk = s.fields.map((f) => f.key)
        expect(new Set(fk).size, `${s.key}: unique field keys`).toBe(fk.length)
        expect(s.fields.some((f) => !f.optional), `${s.key}: some fields are on by default`).toBe(true)
        for (const f of s.fields) expect(f.label.trim(), `${s.key}.${f.key} has a label`).not.toBe('')
      }
      const filters = (spec.filters ?? []).map((f) => f.key)
      expect(new Set(filters).size, 'unique filter keys').toBe(filters.length)
      const c = defaultChoice(spec)
      expect(Object.values(c.sections).some((s) => s.on && s.fields.length > 0), 'something is picked by default').toBe(true)
    })
  }
})
