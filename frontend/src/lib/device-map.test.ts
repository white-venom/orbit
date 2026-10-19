// Request 129: the Map tab's layout and helpers.
import { describe, expect, it } from 'vitest'
import { L, fitText, layoutMap, matches, tileState, type MapData, type MapDevice } from './device-map'

const dev = (id: number, online: MapDevice['online'] = 'online', extra: Partial<MapDevice> = {}): MapDevice => ({
  id,
  name: `PC-${id}`,
  hostname: `PC-${id}`,
  type: 'pc',
  online,
  monitoring_missing: false,
  rdp_only: false,
  user_name: null,
  ip: `192.168.5.${id}`,
  ...extra,
})

const data: MapData = {
  as_of: '2026-10-19T10:00:00Z',
  branches: [
    {
      id: 1,
      name: 'Head office',
      code: 'HO',
      is_head_office: true,
      rooms: [
        { id: 11, name: 'Dealing', code: 'R1', kind: 'office', devices: [dev(1), dev(2, 'offline'), dev(3, 'unknown')] },
        { id: 12, name: 'Empty', code: 'R2', kind: 'office', devices: [] },
      ],
    },
    { id: 2, name: 'Branch 1', code: 'BR1', is_head_office: false, rooms: [{ id: 21, name: 'Front', code: 'R1', kind: 'office', devices: [dev(4)] }] },
  ],
  unplaced: [dev(5, 'online', { monitoring_missing: true })],
}

describe('layoutMap', () => {
  const m = layoutMap(data)
  it('one column per branch, then "No room yet"', () => {
    expect(m.columns.map((c) => c.title)).toEqual(['Head office', 'Branch 1', 'No room yet'])
    expect(m.columns[2].unplaced).toBe(true)
    expect(m.width).toBe(L.pad * 2 + 3 * L.colW + 2 * L.gapX)
  })
  it('counts online and totals per room, branch and the whole office', () => {
    const r = m.columns[0].rooms[0]
    expect([r.online, r.offline, r.total]).toEqual([1, 1, 3])
    expect([m.columns[0].online, m.columns[0].total]).toEqual([1, 3])
    expect([m.root.online, m.root.total]).toEqual([3, 5])
  })
  it('tiles sit in two columns inside their room, rooms never overlap, everything fits in the height', () => {
    const [a, b, c] = m.columns[0].rooms[0].tiles
    expect(a.y).toBe(b.y)
    expect(c.y).toBeGreaterThan(a.y)
    expect(b.x).toBeGreaterThan(a.x)
    const [r1, r2] = m.columns[0].rooms
    expect(r2.y).toBeGreaterThanOrEqual(r1.y + r1.h)
    for (const col of m.columns) expect(col.bottom).toBeLessThanOrEqual(m.height)
  })
})

describe('helpers', () => {
  it('tile state: online, monitoring missing, offline, unknown', () => {
    expect(tileState(dev(1))).toBe('online')
    expect(tileState(dev(1, 'online', { monitoring_missing: true }))).toBe('missing')
    expect(tileState(dev(1, 'offline'))).toBe('offline')
  })
  it('fitText cuts long names with an ellipsis', () => {
    expect(fitText('PC-1', 100)).toBe('PC-1')
    expect(fitText('DESKTOP-ACCOUNTS-0001', 66)).toBe('DESKTOP-A…')
  })
  it('search matches name, Windows name, user and IP', () => {
    const d = dev(7, 'online', { name: 'Priyanshu', hostname: 'PRIYANSHU-IT', user_name: 'priyanshu' })
    expect(matches(d, 'it')).toBe(true)
    expect(matches(d, '192.168.5.7')).toBe(true)
    expect(matches(d, 'zzz')).toBe(false)
    expect(matches(d, '  ')).toBe(true)
  })
})
