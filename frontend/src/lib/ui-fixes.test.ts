import { describe, expect, it } from 'vitest'
import { mergeSeries, seriesStep } from './chart'
import { absoluteDate, absoluteTime, daysAgo, shortDate, softwareVersion, DASH } from './format'
import { filterPortGroups, groupOpenPorts, portGroupSummary, reachLabel } from './open-ports'
import { locationLabel, notCheckingInHint } from './agent-updates'
import type { RiskyPort } from './types'

const iso = (sec: number) => new Date(sec * 1000).toISOString().replace('.000', '')

describe('network chart rows (mergeSeries)', () => {
  const base = 1_790_000_040 // a minute boundary
  it('lines up download and upload points that are a few seconds apart', () => {
    const rx: [string, number][] = Array.from({ length: 10 }, (_, i) => [iso(base + 60 * i + 37), 1000 + i])
    const tx: [string, number][] = Array.from({ length: 10 }, (_, i) => [iso(base + 60 * i + 39), 50])
    const rows = mergeSeries([
      { key: 'rx', points: rx },
      { key: 'tx', points: tx },
    ])
    expect(rows).toHaveLength(10) // not 20 rows with one value each (which drew no line at all)
    expect(rows.every((r) => r.rx !== null && r.tx !== null)).toBe(true)
    expect(rows[3]).toMatchObject({ rx: 1003, tx: 50 })
  })

  it('also lines up when the second series sits just before the minute of the first', () => {
    const rx: [string, number][] = Array.from({ length: 5 }, (_, i) => [iso(base + 60 * i + 1), 1])
    const tx: [string, number][] = Array.from({ length: 5 }, (_, i) => [iso(base + 60 * i - 2), 2])
    const rows = mergeSeries([
      { key: 'rx', points: rx },
      { key: 'tx', points: tx },
    ])
    expect(rows).toHaveLength(5)
    expect(rows.every((r) => r.rx === 1 && r.tx === 2)).toBe(true)
  })

  it('keeps a real gap as a gap (an empty row breaks the line)', () => {
    const minutes = [0, 1, 2, 3, 12, 13, 14]
    const cpu: [string, number][] = minutes.map((m) => [iso(base + 60 * m + 5), 10])
    const rows = mergeSeries([{ key: 'cpu', points: cpu }])
    expect(rows).toHaveLength(8)
    const gap = rows.findIndex((r) => r.cpu === null)
    expect(gap).toBe(4)
    expect(rows[gap].t).toBe((base + 3 * 60 + 5 + 60) * 1000)
  })

  it('leaves a single steady series alone (CPU / RAM charts)', () => {
    const ram: [string, number][] = Array.from({ length: 60 }, (_, i) => [iso(base + 60 * i + 20), 40 + (i % 3)])
    const rows = mergeSeries([{ key: 'ram', points: ram }])
    expect(rows).toHaveLength(60)
    expect(rows.map((r) => r.ram)).toEqual(ram.map(([, v]) => v))
    expect(seriesStep(ram)).toBe(60_000)
  })

  it('handles empty input and hourly (7 day) points', () => {
    expect(mergeSeries([])).toEqual([])
    expect(mergeSeries([{ key: 'rx', points: [] }])).toEqual([])
    const hour = 1_789_999_200
    const rx: [string, number][] = [0, 1, 2].map((i) => [iso(hour + 3600 * i), 5])
    const tx: [string, number][] = [0, 1, 2].map((i) => [iso(hour + 3600 * i), 6])
    expect(mergeSeries([{ key: 'rx', points: rx }, { key: 'tx', points: tx }])).toHaveLength(3)
  })
})

describe('dates', () => {
  it('writes "Sep", never "Sept", in India time', () => {
    expect(absoluteTime('2026-09-24T04:45:00Z')).toBe('24 Sep 2026, 10:15')
    expect(absoluteDate('2026-09-24T20:00:00Z')).toBe('25 Sep 2026') // 01:30 IST the next day
    expect(shortDate(Date.parse('2026-09-05T00:00:00Z'))).toBe('05 Sep')
    expect(absoluteTime(null)).toBe(DASH)
    expect(absoluteTime('not a date')).toBe(DASH)
  })

  it('says today / yesterday / N days ago by calendar day', () => {
    const now = Date.parse('2026-09-28T09:00:00Z') // 14:30 IST
    expect(daysAgo('2026-09-28T07:00:00Z', now)).toBe('today')
    expect(daysAgo('2026-09-27T10:00:00Z', now)).toBe('yesterday') // 23 h ago: never "0 days ago"
    expect(daysAgo('2026-09-27T19:00:00Z', now)).toBe('today') // 00:30 IST on the 28th
    expect(daysAgo('2026-09-23T09:00:00Z', now)).toBe('5 days ago')
    expect(daysAgo(null, now)).toBe(DASH)
  })

  it('shows a date-time "version" (Mesh Agent) as a date', () => {
    expect(softwareVersion('2026-02-16 06:13:44.000+05:30')).toEqual({ text: '16 Feb 2026', isDate: true })
    expect(softwareVersion('2026-02-16')).toEqual({ text: '16 Feb 2026', isDate: true })
    expect(softwareVersion('8.1.0')).toEqual({ text: '8.1.0', isDate: false })
    expect(softwareVersion('2024.1')).toEqual({ text: '2024.1', isDate: false })
    expect(softwareVersion('')).toEqual({ text: DASH, isDate: false })
  })
})

const risk = (over: Partial<RiskyPort>): RiskyPort => ({
  proto: 'tcp',
  port: 3389,
  address: '0.0.0.0',
  process: 'svchost',
  name: 'Remote Desktop (RDP)',
  severity: 'warning',
  reason: 'r',
  fix: 'f',
  ...over,
})

describe('open ports grouped by service', () => {
  const open_ports = [
    { proto: 'tcp' as const, port: 3389, address: '0.0.0.0', process: 'svchost' },
    { proto: 'tcp' as const, port: 3389, address: '::', process: 'svchost' },
    { proto: 'tcp' as const, port: 49664, address: '0.0.0.0', process: 'lsass' },
    { proto: 'tcp' as const, port: 49664, address: '::', process: 'lsass' },
    { proto: 'udp' as const, port: 1900, address: '192.168.5.68', process: 'svchost' },
    { proto: 'udp' as const, port: 1900, address: 'fe80::1%6', process: 'svchost' },
    { proto: 'udp' as const, port: 1900, address: '127.0.0.1', process: 'svchost' },
    { proto: 'udp' as const, port: 5353, address: '0.0.0.0', process: 'chrome' },
    { proto: 'udp' as const, port: 5353, address: '::', process: 'svchost' },
    { proto: 'tcp' as const, port: 10050, address: '127.0.0.1', process: 'zabbix_agent2' },
    { proto: 'tcp' as const, port: 5900, address: '0.0.0.0', process: 'vncserver' },
    { proto: 'tcp' as const, port: 5900, address: '::', process: 'vncserver' },
  ]
  const risky_ports = [
    risk({ address: '0.0.0.0' }),
    risk({ address: '::' }),
    risk({ proto: 'udp', port: 1900, address: '192.168.5.68', name: 'SSDP / UPnP', severity: 'info' }),
    risk({ proto: 'udp', port: 1900, address: 'fe80::1%6', name: 'SSDP / UPnP', severity: 'info' }),
    risk({ port: 5900, address: '0.0.0.0', process: 'vncserver', name: 'VNC', severity: 'critical' }),
    risk({ port: 5900, address: '::', process: 'vncserver', name: 'VNC', severity: 'critical' }),
  ]
  const groups = groupOpenPorts({ open_ports, risky_ports })

  it('shows each port + program once, risky first', () => {
    expect(groups.map((g) => `${g.proto} ${g.port} ${g.process}`)).toEqual([
      'tcp 5900 vncserver',
      'tcp 3389 svchost',
      'udp 1900 svchost',
      'udp 5353 chrome',
      'udp 5353 svchost',
      'tcp 10050 zabbix_agent2',
      'tcp 49664 lsass',
    ])
    expect(groups[1].addresses).toEqual(['0.0.0.0', '::'])
    expect(groups[2].risk?.severity).toBe('info')
  })

  it('names where a service listens', () => {
    const by = (port: number, proc: string) => groups.find((g) => g.port === port && g.process === proc)!
    expect(reachLabel(by(3389, 'svchost'))).toBe('All addresses')
    expect(reachLabel(by(5353, 'chrome'))).toBe('All IPv4 addresses')
    expect(reachLabel(by(5353, 'svchost'))).toBe('All IPv6 addresses')
    expect(reachLabel(by(10050, 'zabbix_agent2'))).toBe('This PC only')
    expect(reachLabel(by(1900, 'svchost'))).toBe('192.168.5.68, fe80::1%6, 127.0.0.1')
  })

  it('counts and filters the same rows', () => {
    const s = portGroupSummary(groups)
    expect(s).toEqual({ total: 3, critical: 1, warning: 1, info: 1 })
    expect(filterPortGroups(groups, 'critical').map((g) => g.port)).toEqual([5900])
    expect(filterPortGroups(groups, null)).toHaveLength(groups.length)
  })
})

describe('agent updates wording', () => {
  it('explains "not checking in" per agent version', () => {
    expect(notCheckingInHint({ state: 'not_checking_in', current_version: '0.1.0' })).toBe(
      'Agent 0.1.0 has no updater — reinstall with the current installer',
    )
    expect(notCheckingInHint({ state: 'not_checking_in', current_version: '0.2.1' })).toMatch(/^The updater has not contacted Orbit yet/)
    expect(notCheckingInHint({ state: 'not_checking_in', current_version: null })).toMatch(/^The updater has not contacted Orbit yet/)
    expect(notCheckingInHint({ state: 'no_rollout', current_version: '0.1.0' })).toBeNull()
  })

  it('writes the location as Branch → Room', () => {
    expect(locationLabel({ branch_name: 'head office', room_name: '1' })).toBe('head office → 1')
    expect(locationLabel({ branch_name: 'head office', room_name: null })).toBe('head office')
    expect(locationLabel({ branch_name: null, room_name: null })).toBe('No room')
  })
})
