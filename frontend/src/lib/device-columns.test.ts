import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  ACTIVATION_FILTERS,
  activationText,
  agentVersionOptions,
  matchesAgentFilter,
  readAgentFilter,
  brandLabel,
  columnChoice,
  cpuLabel,
  formatRam,
  formatStorage,
  isPlaceholderSerial,
  readActivationFilter,
  readAntivirusFilter,
  type ColumnEntry,
} from './device-columns'

const REGISTRY: ColumnEntry[] = [
  { key: 'hostname', label: 'Hostname', always: true },
  { key: 'online', label: 'Status', always: true },
  { key: 'type', label: 'Type', defaultVisible: true },
  { key: 'ip', label: 'IP address', defaultVisible: true },
  { key: 'brand', label: 'Brand' },
  { key: 'ram', label: 'RAM' },
]

function fakeStorage(initial: Record<string, string> = {}) {
  const data = new Map(Object.entries(initial))
  return {
    data,
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
    removeItem: (k: string) => void data.delete(k),
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('column choice', () => {
  const choice = columnChoice('test-cols', REGISTRY)

  it('works from the registry: always-shown columns are not optional, defaults come from defaultVisible', () => {
    expect(choice.optional.map((c) => c.key)).toEqual(['type', 'ip', 'brand', 'ram'])
    expect(choice.all).toEqual(['type', 'ip', 'brand', 'ram'])
    expect(choice.defaults).toEqual(['type', 'ip'])
    expect(choice.isDefault(['ip', 'type'])).toBe(true)
    expect(choice.isDefault(['type'])).toBe(false)
  })

  it('a new registry entry needs no other change', () => {
    const more = columnChoice('test-cols', [...REGISTRY, { key: 'data_today', label: 'Data today' }])
    expect(more.all).toContain('data_today')
    expect(more.defaults).toEqual(['type', 'ip'])
    expect(more.parse(JSON.stringify({ v: 1, cols: ['data_today', 'type'] }))).toEqual(['type', 'data_today'])
  })

  it('parses a stored choice in table order and ignores unknown keys', () => {
    expect(choice.parse(JSON.stringify({ v: 1, cols: ['ram', 'type', 'gone'] }))).toEqual(['type', 'ram'])
    expect(choice.parse(JSON.stringify({ v: 1, cols: [] }))).toEqual([])
  })

  it.each([null, '', '{"v":1,"cols":', 'null', '[]', '{"cols":["ram"]}', '{"v":2,"cols":["ram"]}', '{"v":1,"cols":"ram"}', '{"v":1,"cols":[1]}'])(
    'falls back to the default for a bad stored value %j',
    (raw) => {
      expect(choice.parse(raw)).toEqual(['type', 'ip'])
    },
  )

  it('toggles keep the table order', () => {
    expect(choice.toggle(['type', 'ip'], 'brand', true)).toEqual(['type', 'ip', 'brand'])
    expect(choice.toggle(['ram', 'type'], 'ip', true)).toEqual(['type', 'ip', 'ram'])
    expect(choice.toggle(['type', 'ip'], 'type', false)).toEqual(['ip'])
    expect(choice.toggle(['type'], 'hostname', true)).toEqual(['type']) // always-shown keys are not stored
  })

  it('saves a custom choice, removes the key for the default, and survives blocked storage', () => {
    const storage = fakeStorage()
    vi.stubGlobal('window', { localStorage: storage })
    choice.save(['brand', 'type'])
    expect(JSON.parse(storage.data.get('test-cols')!)).toEqual({ v: 1, cols: ['type', 'brand'] })
    expect(choice.load()).toEqual(['type', 'brand'])
    choice.save(['ip', 'type'])
    expect(storage.data.has('test-cols')).toBe(false)
    expect(choice.load()).toEqual(['type', 'ip'])

    const blocked = () => {
      throw new Error('SecurityError')
    }
    vi.stubGlobal('window', { localStorage: { getItem: blocked, setItem: blocked, removeItem: blocked } })
    expect(choice.load()).toEqual(['type', 'ip'])
    expect(() => choice.save(['ram'])).not.toThrow()
  })
})

describe('inventory column values', () => {
  it('shortens brands and processors', () => {
    expect(brandLabel('Dell Inc.')).toBe('Dell')
    expect(brandLabel('Hewlett-Packard')).toBe('HP')
    expect(brandLabel('Gigabyte Technology Co., Ltd.')).toBe('Gigabyte')
    expect(brandLabel('Acme Systems Ltd.')).toBe('Acme Systems')
    expect(brandLabel('  ')).toBeNull()
    expect(cpuLabel('Intel(R) Core(TM) i5-10500 CPU @ 3.10GHz')).toBe('Intel Core i5-10500')
    expect(cpuLabel('AMD Ryzen 5 5600G with Radeon Graphics')).toBe('AMD Ryzen 5 5600G')
    expect(cpuLabel('13th Gen Intel(R) Core(TM) i5-14600K')).toBe('13th Gen Intel Core i5-14600K')
    expect(cpuLabel(null)).toBeNull()
  })

  it('formats RAM and storage', () => {
    expect(formatRam(16)).toBe('16 GB')
    expect(formatRam(31.8)).toBe('31.8 GB')
    expect(formatRam(null)).toBe('—')
    expect(formatStorage(null, 10)).toBe('—')
    expect(formatStorage(512, 120)).toMatch(/GB · .* GB free$/)
    expect(formatStorage(512, null)).not.toContain('free')
  })

  it('knows placeholder serials', () => {
    for (const s of ['Default string', 'To be filled by O.E.M.', '0000000', 'System Serial Number', '', null]) expect(isPlaceholderSerial(s)).toBe(true)
    for (const s of ['5CD1234XYZ', 'PF2ABCDE']) expect(isPlaceholderSerial(s)).toBe(false)
  })

  it('writes the activation text', () => {
    expect(activationText({ status: 'licensed', channel: 'Retail' })).toBe('Activated (Retail)')
    expect(activationText({ status: 'licensed', channel: null })).toBe('Activated')
    expect(activationText({ status: 'unlicensed', channel: 'OEM' })).toBe('Not activated')
    expect(activationText({ status: 'notification', channel: 'Retail' })).toBe('Not activated')
    expect(activationText({ status: 'grace', channel: null })).toBe('Grace period')
  })

  it('reads the list filters from the URL', () => {
    expect(readActivationFilter('not_licensed')).toBe('not_licensed')
    expect(readActivationFilter('yes')).toBe('')
    expect(readAntivirusFilter('off')).toBe('off')
    expect(readAntivirusFilter(null)).toBe('')
    expect(ACTIVATION_FILTERS.map((f) => f.value)).toEqual(['licensed', 'not_licensed', 'unknown'])
  })

  it('filters by the Orbit agent version', () => {
    expect(readAgentFilter('0.3.2')).toBe('0.3.2')
    expect(readAgentFilter('none')).toBe('none')
    expect(readAgentFilter('latest')).toBe('')
    expect(readAgentFilter(null)).toBe('')
    const rows = [{ agent_version: '0.3.2' }, { agent_version: '0.10.0' }, { agent_version: null }, { agent_version: '0.9.1' }, {}]
    expect(agentVersionOptions(rows)).toEqual(['0.10.0', '0.9.1', '0.3.2'])
    expect(rows.filter((d) => matchesAgentFilter(d, '0.3.2'))).toEqual([{ agent_version: '0.3.2' }])
    expect(rows.filter((d) => matchesAgentFilter(d, 'none'))).toHaveLength(2)
    expect(rows.filter((d) => matchesAgentFilter(d, ''))).toHaveLength(5)
  })
})
