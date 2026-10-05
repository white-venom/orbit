import { describe, expect, it } from 'vitest'
import {
  defaultMarketHours,
  exchangeGroups,
  initialLineForm,
  isIp,
  isIpv4,
  lineBody,
  marketHoursLabel,
  pairStatus,
  splitIps,
  validateLineForm,
  withSegments,
} from './lines'
import type { Line, LinePair } from './types'

const line: Line = {
  id: 3,
  name: 'Airtel 1',
  kind: 'internet',
  isp: 'Airtel',
  circuit_id: 'CKT-9',
  speed_mbps: 100,
  branch_id: 1,
  branch_name: 'Head Office',
  gateway_ip: '203.0.113.1',
  static_ips: ['203.0.113.2', '203.0.113.3'],
  firewall_id: 2,
  firewall_port: 'wan1',
  support_phone: '198',
  state: 'up',
  latency_ms: 4,
  loss_pct: 0,
  rx_bps: null,
  tx_bps: null,
  inside_ok: true,
  outside_ok: null,
  static_ip_checks: [],
  uptime_pct_30d: null,
  last_change_at: null,
}

const memberTata: Line = {
  ...line,
  id: 11,
  name: 'Share India Tata',
  kind: 'exchange',
  isp: 'Tata',
  gateway_ip: null,
  static_ips: [],
  member: 'Share India',
  segments: ['NSE'],
  check_method: 'agent',
  check_device_id: 7,
  check_device_name: 'TRADER-PC01',
  probe_ips: ['192.168.28.1'],
  latency_threshold_ms: 50,
  market_hours: { start: '09:00', end: '15:30', days: [0, 1, 2, 3, 4] },
  market_hours_custom: false,
  market_open: true,
  pair_group: 'Share India',
  pair_role: 'primary',
  probe_checks: [],
  market_uptime_today_pct: 100,
  market_uptime_30d_pct: 99.95,
}

describe('internet line form', () => {
  it('splits static IPs typed one per line or with commas', () => {
    expect(splitIps(' 203.0.113.2,203.0.113.3\n\n203.0.113.4 ; ')).toEqual(['203.0.113.2', '203.0.113.3', '203.0.113.4'])
    expect(splitIps('')).toEqual([])
    expect(isIp('203.0.113.2')).toBe(true)
    expect(isIp('2001:db8::1')).toBe(true)
    expect(isIp('203.0.113')).toBe(false)
    expect(isIpv4('2001:db8::1')).toBe(false)
  })

  it('checks the name, speed, branch and IPs in plain words', () => {
    const f = { ...initialLineForm(null), speed: '1 Gbps', gateway: 'router', staticIps: '1.2.3.4, 1.2.3' }
    expect(validateLineForm(f, { branchRequired: true })).toEqual({
      name: 'Name is required',
      speed: 'Whole number of Mbps, e.g. 100',
      branchId: 'Choose a branch',
      gateway: 'Enter an IP address, e.g. 203.0.113.1',
      staticIps: 'Not an IP address: 1.2.3',
    })
    expect(validateLineForm(initialLineForm(line), { branchRequired: true })).toEqual({})
  })

  it('round-trips a saved line into the API body', () => {
    expect(lineBody(initialLineForm(line))).toEqual({
      name: 'Airtel 1',
      kind: 'internet',
      isp: 'Airtel',
      speed_mbps: 100,
      branch_id: 1,
      circuit_id: 'CKT-9',
      gateway_ip: '203.0.113.1',
      static_ips: ['203.0.113.2', '203.0.113.3'],
      support_phone: '198',
      firewall_id: 2,
      firewall_port: 'wan1',
    })
    // No firewall → no firewall port either; empty text → null.
    const body = lineBody({ ...initialLineForm(line), firewallId: '', circuitId: '  ', speed: '' })
    expect(body.firewall_port).toBeNull()
    expect(body.circuit_id).toBeNull()
    expect(body.speed_mbps).toBeNull()
  })
})

describe('trading line form', () => {
  it('starts a new trading line on the agent method with a 50 ms limit', () => {
    const f = initialLineForm(null, 'exchange')
    expect(f.kind).toBe('exchange')
    expect([f.segments, f.marketStart, f.marketEnd, f.marketDays, f.latencyThreshold, f.checkMethod]).toEqual([
      [],
      '09:00',
      '15:30',
      [0, 1, 2, 3, 4],
      '50',
      'agent',
    ])
  })

  it('moves untouched market hours to the union of the segments, keeps edited ones', () => {
    const f = withSegments(initialLineForm(null, 'exchange'), ['NSE'])
    expect([f.marketStart, f.marketEnd]).toEqual(['09:00', '15:30'])
    const mcx = withSegments(f, ['MCX', 'NSE'])
    expect(mcx.segments).toEqual(['NSE', 'MCX'])
    expect([mcx.marketStart, mcx.marketEnd]).toEqual(['09:00', '23:30'])
    expect(withSegments(mcx, ['NSE']).marketEnd).toBe('15:30')
    const edited = withSegments({ ...f, marketEnd: '15:00' }, ['NSE', 'MCX'])
    expect([edited.marketStart, edited.marketEnd]).toEqual(['09:00', '15:00'])
    expect(defaultMarketHours(['BSE', 'NCDEX'])).toEqual({ start: '09:00', end: '17:00', days: [0, 1, 2, 3, 4] })
  })

  it('needs segments, IPv4 gateway IPs, a checker PC, a sane latency limit and valid hours', () => {
    const base = { ...initialLineForm(null, 'exchange'), name: 'Share India Airtel' }
    expect(validateLineForm(base, { branchRequired: false })).toEqual({
      segments: 'Tick at least one segment the line carries',
      probeIps: 'Enter at least one gateway IP to ping',
      checkDeviceId: 'Choose the PC that pings this line',
    })
    const bad = {
      ...base,
      segments: ['NSE' as const],
      checkDeviceId: '7',
      probeIps: '192.168.22.1, 2001:db8::1',
      latencyThreshold: '0',
      marketStart: '16:00',
      marketEnd: '10:00',
    }
    expect(validateLineForm(bad, { branchRequired: false })).toEqual({
      probeIps: 'Not an IPv4 address: 2001:db8::1',
      latencyThreshold: 'Whole number of ms, 1 to 10000, e.g. 50',
      marketHours: 'The market must close after it opens (same day)',
    })
    const server = { ...base, segments: ['BSE' as const], probeIps: '192.168.10.1', checkMethod: 'server' as const, marketDays: [] }
    expect(validateLineForm(server, { branchRequired: false })).toEqual({ marketHours: 'Choose at least one trading day' })
    const many = { ...server, marketDays: [0], probeIps: Array.from({ length: 9 }, (_, i) => `192.168.22.${i + 1}`).join('\n') }
    expect(validateLineForm(many, { branchRequired: false }).probeIps).toBe('Up to 8 IPs per line')
  })

  it('builds the trading-line body without gateway or static IPs', () => {
    const f = { ...initialLineForm(memberTata), probeIps: '192.168.28.1\n192.168.28.1', pairGroup: ' ' }
    expect(lineBody(f)).toMatchObject({
      kind: 'exchange',
      member: 'Share India',
      segments: ['NSE'],
      isp: 'Tata',
      gateway_ip: null,
      static_ips: [],
      probe_ips: ['192.168.28.1'],
      latency_threshold_ms: 50,
      market_hours: { start: '09:00', end: '15:30', days: [0, 1, 2, 3, 4] },
      pair_role: 'primary',
      pair_group: null,
      check_method: 'agent',
      check_device_id: 7,
    })
    // The server method sends no checker PC.
    expect(lineBody({ ...f, checkMethod: 'server' }).check_device_id).toBeNull()
    // The group only shows in the form when it differs from the member.
    expect(initialLineForm(memberTata).pairGroup).toBe('')
    expect(initialLineForm({ ...memberTata, pair_group: 'NSE-FO' }).pairGroup).toBe('NSE-FO')
  })

  it('labels market hours and group states in words', () => {
    expect(marketHoursLabel({ start: '09:00', end: '23:30', days: [0, 1, 2, 3, 4] })).toBe('Mon–Fri 09:00–23:30 IST')
    expect(marketHoursLabel({ start: '09:00', end: '23:30', days: [0, 1, 2, 3, 4], winter_end: '23:55' })).toBe(
      'Mon–Fri 09:00–23:30 IST (to 23:55 Nov–Mar)',
    )
    expect(marketHoursLabel({ start: '10:00', end: '12:00', days: [0, 2], winter_end: null })).toBe('Mon, Wed 10:00–12:00 IST')
    expect(marketHoursLabel(null)).toBe('Not set')
    expect(pairStatus.lost).toEqual({ kind: 'crit', label: 'Connectivity lost' })
    expect(pairStatus.backup.kind).toBe('warn')
  })

  it('groups trading lines by the API groups, in order', () => {
    const memberAirtel: Line = { ...memberTata, id: 12, name: 'Share India Airtel', isp: 'Airtel', pair_role: 'backup' }
    const odd: Line = { ...memberTata, id: 13, name: 'Loose line' }
    const pairs: LinePair[] = [
      {
        group: 'Share India',
        member: 'Share India',
        segments: ['NSE'],
        label: 'Share India — primary Tata, backup Airtel',
        state: 'ok',
        title: 'Share India: all 2 lines up',
        line_ids: [11, 12],
        market_open: true,
      },
    ]
    const g = exchangeGroups([line, memberAirtel, memberTata, odd], pairs)
    expect(g.map((x) => [x.pair?.group ?? null, x.lines.map((l) => l.id)])).toEqual([
      ['Share India', [11, 12]],
      [null, [13]],
    ])
    expect(exchangeGroups([line], undefined)).toEqual([])
  })
})
