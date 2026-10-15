import { describe, expect, it } from 'vitest'
import {
  appItems,
  appsSummary,
  processItems,
  formatBytesRate,
  formatMemMb,
  formatShare,
  hasUsersView,
  lockedView,
  sessionTimeText,
  sortUsersByCpu,
  stackSegments,
  stackTotal,
} from './users'

describe('sessionTimeText (request 108)', () => {
  const now = Date.parse('2026-10-15T12:00:00Z')
  it('says "Connected for" for active and idle sessions', () => {
    expect(sessionTimeText({ state: 'active', connect_at: '2026-10-15T09:55:00Z', logon_at: '2026-10-14T00:00:00Z' }, now)).toBe('Connected for 2h 5m')
    expect(sessionTimeText({ state: 'idle', logon_at: '2026-10-15T11:30:00Z' }, now)).toBe('Connected for 30m')
    expect(sessionTimeText({ state: 'active' }, now)).toBeNull()
  })
  it('says "Last used" for a disconnected session, using the newer of disconnect and last input', () => {
    expect(sessionTimeText({ state: 'disconnected', disconnect_at: '2026-10-15T09:00:00Z' }, now)).toBe('Last used 3h ago')
    expect(sessionTimeText({ state: 'disconnected', disconnect_at: '2026-10-15T09:00:00Z', last_input_at: '2026-10-15T11:00:00Z' }, now)).toBe('Last used 1h ago')
    expect(sessionTimeText({ state: 'disconnected' }, now)).toBeNull()
  })
})
import type { UserLoad } from './types'

function load(session_id: number, cpu_pct: number | null, mem_pct: number | null = null): UserLoad {
  return { session_id, username: `user${session_id}`, state: 'active', cpu_pct, mem_mb: null, mem_pct }
}

describe('users view helpers', () => {
  it('shows the tab only for Windows machines with the agent', () => {
    expect(hasUsersView({ type: 'pc', discovered_by: 'agent' })).toBe(true)
    expect(hasUsersView({ type: 'rdp_server' })).toBe(true)
    expect(hasUsersView({ type: 'server', discovered_by: 'agent' })).toBe(true)
    expect(hasUsersView({ type: 'rdp_client', discovered_by: 'agent' })).toBe(true)
    expect(hasUsersView({ type: 'rdp_client', discovered_by: 'rdp' })).toBe(false)
    expect(hasUsersView({ type: 'switch', discovered_by: 'manual' })).toBe(false)
    expect(hasUsersView({ type: 'printer' })).toBe(false)
  })

  it('formats memory, I/O rates and shares', () => {
    expect(formatMemMb(null)).toBe('—')
    expect(formatMemMb(812.4)).toBe('812 MB')
    expect(formatMemMb(3276.8)).toBe('3.2 GB')
    expect(formatMemMb(131072)).toBe('128 GB')
    expect(formatBytesRate(undefined)).toBe('—')
    expect(formatBytesRate(0)).toBe('0 B/s')
    expect(formatBytesRate(340_000)).toBe('340 KB/s')
    expect(formatBytesRate(1_234_567)).toBe('1.2 MB/s')
    expect(formatBytesRate(-5)).toBe('0 B/s')
    expect(formatShare(null)).toBe('—')
    expect(formatShare(0)).toBe('0.0%')
    expect(formatShare(3.25)).toBe('3.3%')
    expect(formatShare(45.4)).toBe('45%')
  })

  it('sorts users busiest first, unknown CPU last', () => {
    const users = [
      { session_id: 3, cpu_pct: null, mem_mb: 900 },
      { session_id: 2, cpu_pct: 5, mem_mb: 100 },
      { session_id: 1, cpu_pct: 5, mem_mb: 300 },
      { session_id: 4, cpu_pct: 20, mem_mb: 50 },
    ]
    expect(sortUsersByCpu(users).map((u) => u.session_id)).toEqual([4, 1, 2, 3])
    expect(users[0].session_id).toBe(3) // input untouched
  })

  it('summarises apps without .exe', () => {
    const apps = ['chrome.exe', 'EXCEL.EXE', 'Tally.exe', 'explorer'].map((name) => ({ name, count: 1, cpu_pct: 1, mem_mb: 10 }))
    expect(appsSummary(apps)).toEqual({ names: ['chrome', 'EXCEL', 'Tally'], rest: 1 })
    expect(appsSummary([])).toEqual({ names: [], rest: 0 })
  })

  it('lists every app for the "+N" popover, busiest CPU first, with count, CPU and RAM', () => {
    const items = appItems([
      { name: 'explorer.exe', count: 1, cpu_pct: 0.4, mem_mb: 80 },
      { name: 'chrome.exe', count: 12, cpu_pct: 18, mem_mb: 2100 },
      { name: 'Code.exe', count: 3, cpu_pct: null, mem_mb: 900 },
      { name: 'Tally.exe', count: 1, cpu_pct: 18, mem_mb: 300 },
    ])
    expect(items.map((i) => i.label)).toEqual(['chrome', 'Tally', 'explorer', 'Code'])
    expect(items[0].detail).toBe('12 running · CPU 18% · RAM 2.1 GB')
    expect(items[1].detail).toBe('CPU 18% · RAM 300 MB')
    expect(items[3].detail).toBe('3 running · CPU — · RAM 900 MB')
  })

  it('lists session programs with window title, and CPU / RAM only when known', () => {
    const items = processItems([
      { name: 'notepad.exe', title: 'todo.txt', cpu_pct: null, mem_mb: null },
      { name: 'EXCEL.EXE', title: 'Sales.xlsx', cpu_pct: 4.2, mem_mb: 420 },
    ])
    expect(items.map((i) => [i.label, i.detail])).toEqual([
      ['EXCEL', 'Sales.xlsx · CPU 4.2% · RAM 420 MB'],
      ['notepad', 'todo.txt'],
    ])
  })

  it('builds stacked segments: top 4 users in fixed slots, then others', () => {
    const loads = [load(1, 2), load(2, 30), load(3, 0), load(4, 8), load(5, 5), load(6, null), load(7, 4), load(8, 1)]
    const segs = stackSegments(loads, 'cpu')
    expect(segs.map((s) => [s.label, s.value, s.slot])).toEqual([
      ['user2', 30, 1],
      ['user4', 8, 2],
      ['user5', 5, 3],
      ['user7', 4, 4],
      ['4 other users', 3, 5],
    ])
    expect(stackTotal(segs)).toBe(50)
  })

  it('keeps each user in the same colour slot in the CPU and RAM bars', () => {
    const loads = [load(1, 10, 5), load(2, 2, 40), load(3, 0, 0)]
    const cpu = stackSegments(loads, 'cpu')
    const ram = stackSegments(loads, 'ram')
    expect(cpu.map((s) => [s.label, s.slot])).toEqual([
      ['user1', 1],
      ['user2', 2],
    ])
    expect(ram.map((s) => [s.label, s.slot, s.value])).toEqual([
      ['user1', 1, 5],
      ['user2', 2, 40],
    ])
  })

  it('uses the RAM share for the RAM bar and caps the total at 100', () => {
    const segs = stackSegments([load(1, 1, 70), load(2, 1, 50)], 'ram')
    expect(segs.map((s) => s.label)).toEqual(['user1', 'user2'])
    expect(stackTotal(segs)).toBe(100)
    expect(stackSegments([load(1, 1, 10), load(2, 1, 5)], 'ram', 1).at(-1)).toEqual({
      key: 'others',
      label: '1 other user',
      value: 5,
      slot: 5,
    })
    expect(stackSegments([], 'cpu')).toEqual([])
  })
})

describe('lockedView', () => {
  const now = Date.parse('2026-10-13T09:30:00Z')
  it('says "Locked" with since when for a signed-in session whose screen is locked', () => {
    const v = lockedView({ locked_at: '2026-10-13T09:18:00Z', state: 'active' }, now)
    expect(v?.status).toEqual({ kind: 'unknown', label: 'Locked' })
    expect(v?.since).toBe('locked 12m')
  })
  it('nothing when not locked, not known, or disconnected (that state says more)', () => {
    expect(lockedView({ locked_at: null, state: 'active' }, now)).toBeNull()
    expect(lockedView({ state: 'idle' }, now)).toBeNull()
    expect(lockedView({ locked_at: '2026-10-13T09:18:00Z', state: 'disconnected' }, now)).toBeNull()
    expect(lockedView({ locked_at: 'not a time', state: 'active' }, now)).toBeNull()
  })
})
