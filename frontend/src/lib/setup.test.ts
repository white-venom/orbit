import { describe, expect, it } from 'vitest'
import QRCode from 'qrcode'
import { qrPath, QR_QUIET_ZONE } from './qr'
import {
  CODE_ALPHABET,
  cleanField,
  codeFromHash,
  codeStateStatus,
  codeWhere,
  consentLine,
  deviceLabel,
  deviceNames,
  isRequestedRoom,
  normalizeCode,
  orbitGetUrl,
  timeLeft,
  usesText,
  withCode,
} from './setup'

const loc = (href: string) => {
  const u = new URL(href)
  return { protocol: u.protocol, hostname: u.hostname, port: u.port, origin: u.origin }
}

describe('install codes', () => {
  it('uses the backend alphabet: 32 characters, none that look alike', () => {
    expect(CODE_ALPHABET).toHaveLength(32)
    expect(new Set(CODE_ALPHABET).size).toBe(32)
    for (const c of 'ILOU') expect(CODE_ALPHABET).not.toContain(c)
  })

  it('reads a code the way people type it', () => {
    expect(normalizeCode('k7p-4qx-m2')).toBe('K7P-4QX-M2')
    expect(normalizeCode(' K7P 4QX M2 ')).toBe('K7P-4QX-M2')
    expect(normalizeCode('OAB-IL1-23')).toBe('0AB-111-23')
    for (const bad of ['', null, undefined, 'K7P-4QX', 'K7P-4QX-M2X', 'U7P-4QX-M2', 'K7P-4QX-M!']) expect(normalizeCode(bad)).toBeNull()
  })

  it('takes the code from the page fragment only', () => {
    expect(codeFromHash('#code=K7P-4QX-M2')).toBe('K7P-4QX-M2')
    expect(codeFromHash('#code=k7p4qxm2&x=1')).toBe('K7P-4QX-M2')
    expect(codeFromHash('')).toBeNull()
    expect(codeFromHash('#code=hello')).toBeNull()
    expect(codeFromHash('#other=K7P-4QX-M2')).toBeNull()
  })

  it('builds links with the code in the fragment', () => {
    expect(withCode('https://orbit-setup.vercel.app', 'K7P-4QX-M2')).toBe('https://orbit-setup.vercel.app/#code=K7P-4QX-M2')
    expect(withCode('https://x.app/setup#old', 'K7P-4QX-M2')).toBe('https://x.app/setup#code=K7P-4QX-M2')
    // A new PC has no "orbit" hosts entry: the Orbit page link uses the host's main IP.
    expect(orbitGetUrl(loc('https://orbit:8443/admin/install-codes'), 'K7P-4QX-M2')).toBe('https://192.168.5.67:8443/get#code=K7P-4QX-M2')
    expect(orbitGetUrl(loc('https://192.168.72.67:8443/x'))).toBe('https://192.168.5.67:8443/get')
    expect(orbitGetUrl(loc('http://localhost:5173/x'), 'K7P-4QX-M2')).toBe('http://localhost:5173/get#code=K7P-4QX-M2')
  })

  it('describes a code', () => {
    expect(usesText({ uses: 3, max_uses: 10 })).toBe('3 of 10 PCs')
    expect(usesText({ uses: 0, max_uses: 1 })).toBe('0 of 1 PC')
    expect(codeWhere({ branch_name: 'Head Office', room_name: 'Sales' })).toBe('Head Office → Sales')
    expect(codeWhere({ branch_name: 'Branch 1', room_name: null })).toBe('Branch 1 (any room)')
    expect(codeWhere({ branch_name: null, room_name: null })).toBe('Any room you manage')
    expect(codeStateStatus.active.kind).toBe('ok')
    expect(codeStateStatus.revoked.label).toBe('Cancelled')
    const now = Date.parse('2026-09-30T10:00:00Z')
    expect(timeLeft('2026-09-30T10:20:00Z', now)).toBe('in 20m')
    expect(timeLeft('2026-09-30T15:00:00Z', now)).toBe('in 5h')
    expect(timeLeft('2026-10-03T10:00:00Z', now)).toBe('in 3d')
    expect(timeLeft('2026-09-30T09:00:00Z', now)).toBe('ended')
  })
})

describe('device details', () => {
  it('names a device by its alias with the Windows name', () => {
    expect(deviceNames({ hostname: 'DESKTOP-7GH2K1Q', alias: 'Sales desk 26' })).toEqual({
      primary: 'Sales desk 26',
      secondary: 'DESKTOP-7GH2K1Q',
    })
    expect(deviceNames({ hostname: 'HO-R1-PC01', alias: null })).toEqual({ primary: 'HO-R1-PC01', secondary: null })
    expect(deviceNames({ hostname: 'HO-R1-PC01', alias: 'ho-r1-pc01' }).secondary).toBeNull()
    expect(deviceLabel({ hostname: 'DESKTOP-7GH2K1Q', alias: 'Sales desk 26' })).toBe('Sales desk 26 (DESKTOP-7GH2K1Q)')
  })

  it('says who agreed and when', () => {
    expect(consentLine(null)).toBe('No consent recorded')
    expect(consentLine({ at: '2026-09-30T04:45:00Z', by: 'Neha Verma', version: '2026-09-30' })).toBe(
      'Agreed by Neha Verma on 30 Sep 2026, 10:15',
    )
  })

  it('tells a room asked for in Orbit Setup from an RDP record’s room', () => {
    expect(isRequestedRoom({ suggested_room_id: 4, placement_note: 'Requested in Orbit Setup: Head Office → Sales' })).toBe(true)
    expect(isRequestedRoom({ suggested_room_id: 4, placement_note: 'Chosen on the PC: Head Office → IT' })).toBe(true)
    expect(isRequestedRoom({ suggested_room_id: 4, placement_note: 'Was in Branch 1 → Billing as an RDP-connected PC' })).toBe(false)
    expect(isRequestedRoom({ suggested_room_id: null, placement_note: 'Requested in Orbit Setup: x' })).toBe(false)
  })

  it('clears empty fields', () => {
    expect(cleanField('  Front desk ')).toBe('Front desk')
    expect(cleanField('   ')).toBeNull()
  })
})

describe('QR code', () => {
  it('draws the modules of the bundled encoder with a quiet zone', () => {
    const value = 'https://192.168.5.67:8443/get#code=K7P-4QX-M2'
    const { d, size } = qrPath(value)
    const qr = QRCode.create(value, { errorCorrectionLevel: 'M' })
    expect(size).toBe(qr.modules.size + 2 * QR_QUIET_ZONE)
    const dark = Array.from(qr.modules.data).filter(Boolean).length
    expect(d.match(/M/g)).toHaveLength(dark)
    // The top-left finder pattern starts right after the quiet zone.
    expect(d.startsWith(`M${QR_QUIET_ZONE} ${QR_QUIET_ZONE}h1v1h-1z`)).toBe(true)
  })
})
