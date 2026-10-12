import { describe, expect, it } from 'vitest'
import {
  fingerprintError,
  firewallBody,
  initialForm,
  initialWanRows,
  intakeSummary,
  isPrivateIPv4,
  mgmtIpError,
  mgmtIpHint,
  normalizeFingerprint,
  portError,
  savedAfterEdit,
  validateFirewallForm,
  wanLineChanges,
  wanPortError,
  type FirewallForm,
} from './firewall'
import { snmpV3Body, snmpV3Touched, emptySnmpV3 } from './snmp'
import type { Firewall, Line } from './types'

describe('log intake line (security review C6)', () => {
  it('says what each receiver took in and dropped, and counts every loss', () => {
    const ok = intakeSummary({
      window_hours: 24,
      syslog: { received: 125000, over_limit: 0, dropped: 0, last_sample_at: null },
      traps: null,
    })
    expect(ok).toEqual({ lost: 0, parts: ['Syslog: 1,25,000 received, 0 over the rate limit, 0 dropped (queue full)'] })
    const bad = intakeSummary({
      window_hours: 24,
      syslog: { received: 10, over_limit: 3, dropped: 2, last_sample_at: null },
      traps: { received: 9, passed: 5, too_large: 1, over_limit: 2, log_full: 1 },
    })
    expect(bad.lost).toBe(9)
    expect(bad.parts[1]).toBe('SNMP traps: 9 received, 2 over the rate limit, 1 too large, 1 not written (log full)')
  })
})

function fw(over: Partial<Firewall> = {}): Firewall {
  return {
    id: 7,
    name: 'HO-FGT-01',
    brand: 'fortigate',
    model: '40F',
    mgmt_ip: '192.168.5.1',
    branch_id: 1,
    branch_name: 'Head Office',
    firmware: null,
    health: 'ok',
    online: 'online',
    cpu_pct: null,
    mem_pct: null,
    sessions: null,
    uptime_seconds: null,
    wan: [],
    vpn_tunnels: [],
    threats_24h: null,
    api_connected: false,
    snmp_connected: false,
    snmp_saved: true,
    api_saved: true,
    ...over,
  }
}

function line(id: number, over: Partial<Line> = {}): Line {
  return {
    id,
    name: `Line ${id}`,
    kind: 'internet',
    isp: 'ISP',
    circuit_id: null,
    speed_mbps: null,
    branch_id: 1,
    branch_name: null,
    gateway_ip: null,
    static_ips: [],
    firewall_id: null,
    firewall_port: null,
    support_phone: null,
    state: 'up',
    latency_ms: null,
    loss_pct: null,
    rx_bps: null,
    tx_bps: null,
    inside_ok: null,
    outside_ok: null,
    static_ip_checks: [],
    uptime_pct_30d: null,
    last_change_at: null,
    ...over,
  }
}

function newForm(over: Partial<FirewallForm> = {}): FirewallForm {
  return { ...initialForm(null), name: 'BR1-FGT', mgmtIp: '10.10.1.1', branchId: '2', ...over }
}

describe('management IP', () => {
  it('accepts IPv4 LAN and WAN addresses and refuses the ones the server refuses', () => {
    expect(mgmtIpError('192.168.5.1')).toBeNull()
    expect(mgmtIpError(' 203.0.113.9 ')).toBeNull()
    expect(mgmtIpError('')).toBe('Management IP is required')
    expect(mgmtIpError('192.168.5')).toMatch(/valid IPv4/)
    expect(mgmtIpError('256.1.1.1')).toMatch(/valid IPv4/)
    expect(mgmtIpError('fw.local')).toMatch(/valid IPv4/)
    for (const bad of ['127.0.0.1', '169.254.169.254', '0.0.0.0', '224.0.0.1', '255.255.255.255'])
      expect(mgmtIpError(bad), bad).toBe("Use the firewall's LAN or WAN address")
  })

  it('hints when the address is public', () => {
    expect(isPrivateIPv4('10.1.2.3')).toBe(true)
    expect(isPrivateIPv4('172.16.0.1')).toBe(true)
    expect(isPrivateIPv4('172.32.0.1')).toBe(false)
    expect(isPrivateIPv4('192.168.1.1')).toBe(true)
    expect(mgmtIpHint('192.168.1.1')).toBeNull()
    expect(mgmtIpHint('nope')).toBeNull()
    expect(mgmtIpHint('203.0.113.9')).toMatch(/public address/)
  })
})

describe('API fields', () => {
  it('normalizes SHA-256 fingerprints like the server', () => {
    const hex = 'ab'.repeat(32)
    expect(normalizeFingerprint(Array(32).fill('AB').join(':'))).toBe(hex)
    expect(normalizeFingerprint(`sha256/${hex}`)).toBe(hex)
    expect(normalizeFingerprint(`SHA256: ${hex.toUpperCase()}`)).toBe(hex)
    expect(normalizeFingerprint('ab:cd')).toBeNull()
    expect(fingerprintError('')).toBeNull()
    expect(fingerprintError('zz')).toMatch(/64 hex/)
  })

  it('checks ports and WAN interface names', () => {
    expect(portError('')).toBeNull()
    expect(portError('4444')).toBeNull()
    expect(portError('0')).toMatch(/1 to 65535/)
    expect(portError('70000')).toMatch(/1 to 65535/)
    expect(portError('44a')).toMatch(/1 to 65535/)
    expect(wanPortError('wan1')).toBeNull()
    expect(wanPortError('Port2')).toBeNull()
    expect(wanPortError('')).toBeNull()
    expect(wanPortError('wan 1')).toMatch(/without spaces/)
    expect(wanPortError('x'.repeat(41))).toMatch(/40/)
  })
})

describe('validateFirewallForm', () => {
  it('needs a name and a valid IP, and a branch for scoped staff', () => {
    expect(validateFirewallForm(newForm(), null)).toEqual({})
    const e = validateFirewallForm(newForm({ name: ' ', mgmtIp: '127.0.0.1', branchId: '' }), null, { branchRequired: true })
    expect(e).toEqual({ name: 'Name is required', mgmtIp: "Use the firewall's LAN or WAN address", branchId: 'Choose a branch' })
  })

  it('asks for the full SNMPv3 user once something is typed on a new firewall', () => {
    const e = validateFirewallForm(newForm({ snmp: { ...emptySnmpV3(), user: 'orbit', authPass: 'short' } }), null)
    expect(e).toEqual({ snmpAuthPass: 'At least 8 characters', snmpPrivPass: 'Enter the privacy password' })
  })

  it('keeps saved SNMP and API values when editing, unless the IP changes', () => {
    const f = { ...initialForm(fw()), snmp: { ...initialForm(fw()).snmp, user: 'orbit2' }, apiPort: '8443' }
    expect(validateFirewallForm(f, fw())).toEqual({})
    const moved = { ...f, mgmtIp: '192.168.5.2' }
    expect(savedAfterEdit(moved, fw())).toEqual({ snmp: false, api: false })
    expect(validateFirewallForm(moved, fw())).toEqual({
      snmpAuthPass: 'Enter the auth password',
      snmpPrivPass: 'Enter the privacy password',
      apiSecret: 'Enter the API token',
    })
  })

  it('Sophos needs the API username and password together', () => {
    const f = newForm({ brand: 'sophos', apiSecret: 'pw' })
    expect(validateFirewallForm(f, null)).toEqual({ apiUsername: 'Enter the API username' })
    expect(validateFirewallForm({ ...f, apiSecret: '', apiUsername: 'orbit-ro' }, null)).toEqual({
      apiSecret: "Enter the API admin's password",
    })
    expect(validateFirewallForm({ ...f, apiUsername: 'orbit-ro', apiCert: 'zz', apiPort: '0' }, null)).toEqual({
      apiCert: 'A SHA-256 fingerprint has 64 hex characters (colons are fine)',
      apiPort: 'Enter a port from 1 to 65535',
    })
  })
})

describe('firewallBody', () => {
  it('builds a create body with only what was filled', () => {
    expect(firewallBody(newForm(), null)).toEqual({ name: 'BR1-FGT', brand: 'fortigate', mgmt_ip: '10.10.1.1', branch_id: 2 })
    const full = newForm({
      brand: 'sophos',
      model: 'XGS 2100',
      branchId: '',
      snmp: { user: 'orbit', authProto: 'sha256', authPass: 'auth-pass', privProto: 'aes128', privPass: 'priv-pass' },
      apiSecret: 'pw',
      apiUsername: 'orbit-ro',
      apiCert: Array(32).fill('AB').join(':'),
    })
    expect(firewallBody(full, null)).toEqual({
      name: 'BR1-FGT',
      brand: 'sophos',
      model: 'XGS 2100',
      mgmt_ip: '10.10.1.1',
      branch_id: null,
      snmp: {
        version: '3',
        security_name: 'orbit',
        auth_protocol: 'sha256',
        auth_passphrase: 'auth-pass',
        priv_protocol: 'aes128',
        priv_passphrase: 'priv-pass',
      },
      api_token: 'pw',
      api_username: 'orbit-ro',
      api_cert_sha256: 'ab'.repeat(32),
    })
  })

  it('an edit sends only changes and never empty secrets', () => {
    const f = initialForm(fw())
    expect(firewallBody(f, fw())).toEqual({})
    expect(firewallBody({ ...f, model: '', apiPort: '8443' }, fw())).toEqual({ model: null, api_port: 8443 })
    expect(firewallBody({ ...f, snmp: { ...f.snmp, privProto: 'aes256' } }, fw())).toEqual({ snmp: { version: '3', priv_protocol: 'aes256' } })
    expect(firewallBody({ ...f, clearSnmp: true, clearApi: true, apiSecret: 'ignored' }, fw())).toEqual({ snmp: null, api_token: null })
  })

  it('an edit with a new IP falls back to default protocols', () => {
    const f = { ...initialForm(fw()), mgmtIp: '192.168.5.2' }
    const body = firewallBody({ ...f, snmp: { ...f.snmp, user: 'u', authPass: 'a'.repeat(8), privPass: 'p'.repeat(8) } }, fw())
    expect(body.mgmt_ip).toBe('192.168.5.2')
    expect(body.snmp).toMatchObject({ auth_protocol: 'sha256', priv_protocol: 'aes256' })
  })
})

describe('SNMP helpers', () => {
  it('counts a picked protocol as a change only for saved settings', () => {
    expect(snmpV3Touched(emptySnmpV3(), false)).toBe(false)
    expect(snmpV3Touched(emptySnmpV3('', ''), true)).toBe(false)
    expect(snmpV3Touched(emptySnmpV3('aes256', ''), true)).toBe(true)
    expect(snmpV3Body(emptySnmpV3('', ''))).toEqual({ version: '3' })
  })
})

describe('WAN ports', () => {
  it('links, re-ports and unlinks lines', () => {
    const lines = [
      line(1, { firewall_id: 7, firewall_port: 'wan1' }),
      line(2, { firewall_id: 7, firewall_port: 'wan2' }),
      line(3, { firewall_id: 9, firewall_port: 'port1' }),
      line(4),
    ]
    expect(initialWanRows(lines, 7)).toEqual([
      { lineId: 1, port: 'wan1' },
      { lineId: 2, port: 'wan2' },
    ])
    expect(initialWanRows(lines, null)).toEqual([])
    expect(wanLineChanges(initialWanRows(lines, 7), lines, 7)).toEqual([])
    const rows = [
      { lineId: 1, port: ' wan1 ' },
      { lineId: 3, port: 'wan3' },
      { lineId: 4, port: '' },
    ]
    expect(wanLineChanges(rows, lines, 7)).toEqual([
      { id: 3, name: 'Line 3', body: { firewall_id: 7, firewall_port: 'wan3' } },
      { id: 4, name: 'Line 4', body: { firewall_id: 7, firewall_port: null } },
      { id: 2, name: 'Line 2', body: { firewall_id: null, firewall_port: null } },
    ])
  })
})
