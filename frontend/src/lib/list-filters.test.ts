import { describe, expect, it } from 'vitest'
import {
  activeChips,
  applyFilters,
  dayLabel,
  EMPTY_FILTERS,
  filterOptions,
  inDateRange,
  isFiltered,
  matchesWords,
  networkLabel,
  NONE,
  openKey,
  readOpen,
  withoutChip,
  writeOpen,
  type DateFilterDef,
  type FilterDef,
} from './list-filters'
import { requestedBranchText } from './pending'

interface Row {
  id: number
  type: string
  code: string | null
  at: string | null
}

// Midday UTC: the same local day in every office time zone (the filter compares the browser's local days).
const rows: Row[] = [
  { id: 1, type: 'PC', code: 'Sales PCs', at: '2026-10-01T12:00:00Z' },
  { id: 2, type: 'PC', code: null, at: '2026-10-03T12:00:00Z' },
  { id: 3, type: 'Server', code: 'Sales PCs', at: '2026-10-05T12:00:00Z' },
  { id: 4, type: 'PC', code: 'Lab', at: null },
]
const type: FilterDef<Row> = { key: 'type', label: 'Type', values: (r) => [r.type] }
const code: FilterDef<Row> = { key: 'code', label: 'Install code', values: (r) => [r.code], noneLabel: 'No code' }
const date: DateFilterDef<Row> = { label: 'Requested', value: (r) => r.at }

describe('list filters (T5)', () => {
  it('builds the options from the rows, most first, with the "none" option last', () => {
    expect(filterOptions(rows, type)).toEqual([
      { value: 'PC', label: 'PC', count: 3 },
      { value: 'Server', label: 'Server', count: 1 },
    ])
    expect(filterOptions(rows, code)).toEqual([
      { value: 'Sales PCs', label: 'Sales PCs', count: 2 },
      { value: 'Lab', label: 'Lab', count: 1 },
      { value: NONE, label: 'No code', count: 1 },
    ])
  })

  it('filters by value, by "none" and by a date range (inclusive, local days)', () => {
    const ids = (s: typeof EMPTY_FILTERS) => applyFilters(rows, [type, code], date, s).map((r) => r.id)
    expect(ids(EMPTY_FILTERS)).toEqual([1, 2, 3, 4])
    expect(ids({ ...EMPTY_FILTERS, values: { type: 'PC' } })).toEqual([1, 2, 4])
    expect(ids({ ...EMPTY_FILTERS, values: { type: 'PC', code: 'Sales PCs' } })).toEqual([1])
    expect(ids({ ...EMPTY_FILTERS, values: { code: NONE } })).toEqual([2])
    expect(ids({ ...EMPTY_FILTERS, from: '2026-10-02', to: '2026-10-05' })).toEqual([2, 3])
    expect(ids({ ...EMPTY_FILTERS, from: '2026-10-05' })).toEqual([3]) // a row without a time never matches a range
    expect(ids({ ...EMPTY_FILTERS, to: '2026-10-01' })).toEqual([1])
    expect(inDateRange(null, '', '')).toBe(true)
  })

  it('names the active filters as chips and removes one at a time', () => {
    const s = { values: { type: 'PC', code: NONE }, from: '2026-10-01', to: '2026-10-05' }
    expect(activeChips([type, code], date, s)).toEqual([
      { key: 'type', label: 'Type: PC' },
      { key: 'code', label: 'Install code: No code' },
      { key: 'date', label: 'Requested: 01 Oct 2026 – 05 Oct 2026' },
    ])
    expect(activeChips([type], date, { values: {}, from: '2026-10-01', to: '' })[0].label).toBe('Requested: from 01 Oct 2026')
    expect(activeChips([type], date, { values: {}, from: '', to: '2026-10-05' })[0].label).toBe('Requested: until 05 Oct 2026')
    expect(withoutChip(s, 'code').values).toEqual({ type: 'PC' })
    expect(withoutChip(s, 'date')).toMatchObject({ from: '', to: '' })
    expect(isFiltered(s)).toBe(true)
    expect(isFiltered(EMPTY_FILTERS)).toBe(false)
    expect(dayLabel('2026-12-09')).toBe('09 Dec 2026')
  })

  it('searches every word anywhere', () => {
    expect(matchesWords('Front desk DESKTOP-NEW01 192.168.5.10 Sales PCs', 'sales 192.168')).toBe(true)
    expect(matchesWords('Front desk', 'front lab')).toBe(false)
    expect(matchesWords('anything', '  ')).toBe(true)
  })

  it('names the network of an address: the smallest Orbit network, else its /24', () => {
    const nets = [
      { cidr: '192.168.0.0/16', name: 'Office' },
      { cidr: '192.168.72.0/24', name: 'Trading' },
      { cidr: '10.0.0.0/8', name: null },
    ]
    expect(networkLabel('192.168.72.15', nets)).toBe('Trading (192.168.72.0/24)')
    expect(networkLabel('192.168.5.67', nets)).toBe('Office (192.168.0.0/16)')
    expect(networkLabel('10.1.2.3', nets)).toBe('10.0.0.0/8')
    expect(networkLabel('172.16.4.9', nets)).toBe('172.16.4.0/24')
    expect(networkLabel(null, nets)).toBeNull()
    expect(networkLabel('fe80::1', nets)).toBeNull()
  })

  it('remembers each list open or closed per browser, and survives blocked storage', () => {
    const store = new Map<string, string>()
    const storage = { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v) }
    expect(readOpen('waiting', storage)).toBe(true) // open by default
    writeOpen('waiting', false, storage)
    expect(store.get(openKey('waiting'))).toBe('0')
    expect(readOpen('waiting', storage)).toBe(false)
    expect(readOpen('unknown', storage)).toBe(true)
    const blocked = {
      getItem: () => {
        throw new Error('blocked')
      },
      setItem: () => {
        throw new Error('blocked')
      },
    }
    expect(readOpen('waiting', blocked)).toBe(true)
    expect(() => writeOpen('waiting', false, blocked)).not.toThrow()
    expect(readOpen('waiting', null)).toBe(true)
  })

  it('reads the branch of the room a PC asked for', () => {
    expect(requestedBranchText({ placement_note: 'Requested in Orbit Setup: Head Office → Sales', setup_request: null })).toBe('Head Office')
    expect(requestedBranchText({ placement_note: 'Its room as an RDP-connected PC', setup_request: null })).toBeNull()
  })
})
