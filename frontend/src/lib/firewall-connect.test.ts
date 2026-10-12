import { describe, expect, it } from 'vitest'
import { CONNECT_STEPS, PRIV_HELP, connectionView, fingerprintError, normalizeFingerprint, testResultLines } from './firewall'
import { SNMP_AUTH_LABEL, SNMP_PRIV_LABEL, SNMP_PRIV_PROTOCOLS, snmpV3Body, emptySnmpV3 } from './snmp'

const conn = {
  snmp_connected: false,
  snmp_saved: true,
  snmp_error: null as string | null,
  api_connected: false,
  api_saved: true,
  api_error: null as string | null,
}

describe('the firewall card explains a failed connection', () => {
  it('shows the server reason under a failure, with what to ask for', () => {
    const reason = 'No SNMP answer from 192.168.22.200:161 (timeout). Ask the firewall team to allow SNMP from 192.168.5.67: …'
    expect(connectionView({ ...conn, snmp_error: reason }, 'snmp')).toEqual({ kind: 'fail', label: 'SNMP not answering', reason })
    const api = 'FortiOS API: The firewall did not accept the API token (HTTP 401). Ask the firewall team …'
    expect(connectionView({ ...conn, api_error: api }, 'api')).toEqual({ kind: 'fail', label: 'API not answering', reason: api })
  })

  it('is neutral when nothing is set up or the API was not tested yet', () => {
    expect(connectionView({ ...conn, snmp_saved: false }, 'snmp')).toEqual({ kind: 'off', label: 'SNMP not set up', reason: null })
    expect(connectionView({ ...conn, api_saved: false }, 'api')).toEqual({ kind: 'off', label: 'API not set up', reason: null })
    // Only Test connection checks the API: after a restart nothing is known yet, which is not a failure.
    expect(connectionView(conn, 'api')).toEqual({ kind: 'untested', label: 'API not tested yet', reason: null })
  })

  it('says connected and drops any old reason once it works', () => {
    expect(connectionView({ ...conn, snmp_connected: true, snmp_error: 'old' }, 'snmp')).toEqual({ kind: 'ok', label: 'SNMP connected', reason: null })
    expect(connectionView({ ...conn, api_connected: true }, 'api').label).toBe('API connected')
  })

  it('explains a Zabbix host made by hand even when Orbit has no SNMP settings', () => {
    const v = connectionView({ ...conn, snmp_saved: false, snmp_error: 'The firewall could not decrypt …' }, 'snmp')
    expect(v.kind).toBe('fail')
  })

  it('works with an older server that sends no reasons', () => {
    const old = { snmp_connected: false, snmp_saved: true, api_connected: false, api_saved: true }
    expect(connectionView(old, 'snmp')).toEqual({ kind: 'fail', label: 'SNMP not answering', reason: null })
  })
})

describe('Test connection result', () => {
  it('shows the SNMP and the API line separately', () => {
    expect(testResultLines({ message: 'a b', snmp_message: 'SNMP OK.', api_message: 'FortiOS API OK: FortiGate 60F.' })).toEqual([
      { label: 'SNMP', text: 'SNMP OK.' },
      { label: 'API', text: 'FortiOS API OK: FortiGate 60F.' },
    ])
  })

  it('keeps the single message of demo mode and older servers', () => {
    expect(testResultLines({ message: 'Demo mode: no real connection was made.', snmp_message: null, api_message: null })).toEqual([
      { label: null, text: 'Demo mode: no real connection was made.' },
    ])
    expect(testResultLines({ message: 'x' })).toEqual([{ label: null, text: 'x' }])
  })
})

describe('certificate fingerprint as people paste it', () => {
  const hex = '0123456789abcdef'.repeat(4)
  const colons = hex.match(/../g)!.join(':')

  it('accepts browser, Windows, openssl and FortiOS formats', () => {
    for (const text of [
      colons.toUpperCase(),
      colons.replace(/:/g, ' '),
      `SHA256 Fingerprint=${colons.toUpperCase()}`,
      `SHA-256: ${colons}`,
      `SHA-256 Fingerprint ${colons}`,
      `sha256/${hex}`,
      `\u200e${hex}\u200e`,
      `\ufeff ${colons.toUpperCase()} `,
    ])
      expect(normalizeFingerprint(text), text).toBe(hex)
  })

  it('says when the SHA-1 fingerprint was copied instead', () => {
    expect(fingerprintError('AB:'.repeat(19) + 'AB')).toMatch(/SHA-1 fingerprint .*SHA-256/)
    expect(fingerprintError('zz')).toMatch(/64 hex/)
    expect(fingerprintError(`SHA256 Fingerprint=${colons}`)).toBeNull()
  })
})

describe('SNMPv3 options match what the firewalls show', () => {
  it('labels plain "AES" as AES-128 and offers FortiGate AES256 Cisco', () => {
    expect(SNMP_PRIV_LABEL.aes128).toMatch(/AES-128 \(shown as "AES"\)/)
    expect(SNMP_PRIV_LABEL.aes256).toMatch(/AES-256/)
    expect(SNMP_PRIV_PROTOCOLS).toContain('aes256c')
    expect(SNMP_AUTH_LABEL.sha256).toBe('SHA-256')
    expect(PRIV_HELP.fortigate).toMatch(/"AES" is AES-128, "AES256" is AES-256/)
    expect(PRIV_HELP.sophos).toMatch(/"AES" is AES-128/)
  })

  it('sends the protocol keys the server maps to Zabbix', () => {
    expect(snmpV3Body({ ...emptySnmpV3('aes256c'), user: 'orbit', authPass: 'a'.repeat(8), privPass: 'p'.repeat(8) })).toEqual({
      version: '3',
      security_name: 'orbit',
      auth_protocol: 'sha256',
      auth_passphrase: 'a'.repeat(8),
      priv_protocol: 'aes256c',
      priv_passphrase: 'p'.repeat(8),
    })
  })

  it('tells people Orbit adds the firewall to Zabbix itself', () => {
    expect(CONNECT_STEPS.fortigate.join(' ')).toMatch(/Orbit adds the firewall to Zabbix/)
    expect(CONNECT_STEPS.sophos.join(' ')).toMatch(/Orbit adds the firewall to Zabbix/)
  })
})
