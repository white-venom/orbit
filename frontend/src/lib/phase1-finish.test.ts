import { describe, expect, it } from 'vitest'
import {
  cidrError,
  cidrSavedAs,
  gatewayError,
  initialNetworkForm,
  isPublicIpv4,
  networkBody,
  networkInputHint,
  parseCidr,
  removeBlockReason,
  vlanError,
} from './networks'
import { typeForKind, unknownDisplayName, UNKNOWN_APPROVE_TYPES } from './unknown-devices'
import { NOT_REPORTED_LINK, notReportedLabel, readNotReported } from './security'
import { CONNECT_STEPS, firewallHasNoData } from './firewall'
import { auditActionLabel } from './audit'
import type { Network } from './types'

const net = (over: Partial<Network> = {}): Network => ({
  id: 7,
  cidr: '10.44.0.0/24',
  name: 'Guest',
  source: 'manual',
  firewall_id: null,
  branch_id: 2,
  room_id: null,
  gateway: '10.44.0.1',
  vlan: 44,
  purpose: 'internet',
  devices_total: 0,
  devices_online: 0,
  ...over,
})

describe('network form checks', () => {
  it('parses a CIDR and works out the network address', () => {
    expect(parseCidr('192.168.5.7/24')?.network).toBe('192.168.5.0/24')
    expect(parseCidr('10.10.4.130/25')?.network).toBe('10.10.4.128/25')
    expect(parseCidr('10.0.0.0/33')).toBeNull()
    expect(parseCidr('300.1.1.1/24')).toBeNull()
    expect(parseCidr('10.0.0.0')).toBeNull()
  })

  it('explains a bad network in plain words', () => {
    expect(cidrError('')).toMatch(/Enter the network/)
    expect(cidrError('banana')).toMatch(/Not a valid network/)
    expect(cidrError('10.0.0.0/4')).toMatch(/Too large/)
    expect(cidrError('192.168.5.0/24')).toBeNull()
    expect(cidrError('fd00:10::/64')).toBeNull()
    expect(cidrSavedAs('192.168.5.7/24')).toBe('192.168.5.0/24')
  })

  it('sends a public IP to the Lines page and offers the /24 for an office address', () => {
    expect(networkInputHint('115.241.72.138')).toEqual({ kind: 'public', ip: '115.241.72.138' })
    expect(networkInputHint('115.241.72.138/32')).toEqual({ kind: 'public', ip: '115.241.72.138' })
    expect(cidrError('115.241.72.138')).toMatch(/internet \(public\) IP/)
    expect(networkInputHint('192.168.5.67')).toEqual({ kind: 'host', suggestion: '192.168.5.0/24' })
    expect(cidrError('192.168.5.67')).toMatch(/192\.168\.5\.0\/24/)
    expect(networkInputHint('192.168.5.0/24')).toBeNull()
    expect(networkInputHint('115.241.72.136/29')).toBeNull() // a public block with a range is left alone
    expect(isPublicIpv4('115.241.72.138')).toBe(true)
    for (const ip of ['10.1.2.3', '172.20.0.1', '192.168.72.5', '100.64.0.9', '127.0.0.1', '169.254.1.1', '224.0.0.1'])
      expect(isPublicIpv4(ip)).toBe(false)
    expect(cidrSavedAs('192.168.5.0/24')).toBeNull()
  })

  it('checks the gateway is an address inside the network, and the VLAN range', () => {
    expect(gatewayError('', '192.168.5.0/24')).toBeNull()
    expect(gatewayError('192.168.5.1', '192.168.5.0/24')).toBeNull()
    expect(gatewayError('192.168.6.1', '192.168.5.0/24')).toMatch(/inside 192.168.5.0\/24/)
    expect(gatewayError('gw', '192.168.5.0/24')).toMatch(/Not a valid IP/)
    expect(vlanError('')).toBeNull()
    expect(vlanError('44')).toBeNull()
    expect(vlanError('0')).toMatch(/1 to 4094/)
    expect(vlanError('5000')).toMatch(/1 to 4094/)
  })

  it('sends every field on add and only the changed ones on edit', () => {
    const blank = { ...initialNetworkForm(null), cidr: ' 10.44.0.0/24 ', name: '', gateway: '', vlan: '' }
    expect(networkBody(blank, null)).toEqual({ cidr: '10.44.0.0/24', name: null, purpose: 'office', branch_id: null, gateway: null, vlan: null })
    const n = net()
    const form = initialNetworkForm(n)
    expect(networkBody(form, n)).toEqual({})
    expect(networkBody({ ...form, name: '', vlan: '', purpose: 'trading' }, n)).toEqual({ name: null, vlan: null, purpose: 'trading' })
  })

  it('says why a network cannot be removed', () => {
    expect(removeBlockReason(net())).toBeNull()
    expect(removeBlockReason(net({ source: 'agent' }))).toBeNull()
    expect(removeBlockReason(net({ source: 'firewall' }))).toMatch(/comes from a firewall/)
    expect(removeBlockReason(net({ source: 'agent', devices_total: 3 }))).toMatch(/still has 3 devices/)
    expect(removeBlockReason(net({ devices_total: 1 }))).toMatch(/still has 1 device\./)
  })
})

describe('unknown devices', () => {
  it('starts the approve dialog on the type the scan suggests', () => {
    expect(typeForKind('printer')).toBe('printer')
    expect(typeForKind('network_device')).toBe('switch')
    expect(typeForKind('windows')).toBe('pc')
    expect(typeForKind('camera')).toBe('other')
    expect(typeForKind(null)).toBe('other')
    for (const k of ['printer', 'network_device', 'windows', 'linux']) expect(UNKNOWN_APPROVE_TYPES).toContain(typeForKind(k))
  })

  it('names a device by its DNS name, else its IP', () => {
    expect(unknownDisplayName({ hostname: '192.168.5.201', primary_ip: '192.168.5.201' })).toBe('192.168.5.201')
    expect(unknownDisplayName({ hostname: 'NPI3A1B2C', primary_ip: '192.168.5.201' })).toBe('NPI3A1B2C')
  })

  it('has plain audit labels for ignore and restore', () => {
    expect(auditActionLabel('device.ignore')).toBe('Ignored an unknown device')
    expect(auditActionLabel('device.restore')).toBe('Restored an ignored device')
  })
})

describe('security "not reported"', () => {
  it('links each number to the matching device list', () => {
    expect(NOT_REPORTED_LINK.antivirus).toBe('/devices?not_reported=antivirus')
    expect(NOT_REPORTED_LINK.updates).toBe('/devices?not_reported=updates')
    expect(readNotReported('updates')).toBe('updates')
    expect(readNotReported('disks')).toBeNull()
    expect(readNotReported(null)).toBeNull()
    expect(notReportedLabel.antivirus).toBe('Antivirus not reported')
  })
})

describe('firewall with no data', () => {
  const base = { snmp_connected: false, cpu_pct: null, mem_pct: null, sessions: null, uptime_seconds: null }
  it('is "no data" only when nothing at all has arrived', () => {
    expect(firewallHasNoData(base)).toBe(true)
    expect(firewallHasNoData({ ...base, snmp_connected: true })).toBe(false)
    expect(firewallHasNoData({ ...base, cpu_pct: 12 })).toBe(false)
    expect(firewallHasNoData({ ...base, uptime_seconds: 60 })).toBe(false)
  })

  it('has short steps for both brands that name the right Zabbix template', () => {
    expect(CONNECT_STEPS.fortigate.join(' ')).toMatch(/FortiGate by SNMP/)
    expect(CONNECT_STEPS.sophos.join(' ')).toMatch(/Orbit Sophos SFOS by SNMP/)
    for (const steps of Object.values(CONNECT_STEPS)) expect(steps.length).toBeLessThanOrEqual(5)
  })
})
