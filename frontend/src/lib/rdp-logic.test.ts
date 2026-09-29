// Live-audit fixes (2026-09-28): RDP hosts wording, session client labels, the shared-PC hint, per-user sums,
// login sources and reconnects, audit target names.
import { describe, expect, it } from 'vitest'
import { DASH } from './format'
import { auditTarget } from './audit'
import { logonBadge, logonDomain, logonSource } from './logons'
import { clientPlaceText, countByType, hostKinds, hostKindsText, noClientText, sharedPcHint, splitSessions } from './rdp-hosts'
import { measuredOver, sumKnown } from './users'
import type { DeviceDetail, RdpSession } from './types'

describe('RDP hosts', () => {
  it('names the kinds, RDP servers first, and hides zero counts', () => {
    expect(hostKindsText({ shared_pc: 1 })).toBe('1 shared PC')
    expect(hostKindsText({ pc: 2, rdp_server: 12, shared_pc: 1, server: 0 })).toBe('12 RDP servers · 1 shared PC · 2 PCs')
    expect(hostKinds(undefined)).toEqual([])
    expect(countByType([{ type: 'rdp_server' }, { type: 'shared_pc' }, { type: 'rdp_server' }])).toEqual({ rdp_server: 2, shared_pc: 1 })
  })

  it('says "At the machine" only for a connected session without a client name', () => {
    expect(noClientText({ state: 'active', ended_at: null })).toBe('At the machine')
    expect(noClientText({ state: 'idle', ended_at: null })).toBe('At the machine')
    expect(noClientText({ state: 'disconnected', ended_at: null })).toBe('— (disconnected)')
    expect(noClientText({ state: 'active', ended_at: '2026-09-28T08:00:00Z' })).toBe('— (disconnected)')
    // A logged-in user (Users tab) has no end time.
    expect(noClientText({ state: 'active' })).toBe('At the machine')
    expect(noClientText({ state: 'disconnected' })).toBe('— (disconnected)')
  })

  it('uses the same words as the login history for "no client PC"', () => {
    const local = logonSource({ source_host: null, source_ip: null, source_device_id: null, logon_type: 2, event: 'logon' })
    expect(local.kind === 'local' && local.text).toBe(noClientText({ state: 'active', ended_at: null }))
  })

  it('says "Not in Orbit" for a client PC Orbit does not know', () => {
    const base = { client_name: 'DESKTOP-E7RVTJK', client_device_id: null, client_branch_name: null, client_room_name: null }
    expect(clientPlaceText(base)).toBe('Not in Orbit')
    expect(clientPlaceText({ ...base, client_device_id: 4 })).toBe('No room yet')
    expect(clientPlaceText({ ...base, client_device_id: 4, client_branch_name: 'HO', client_room_name: '1' })).toBeNull()
    expect(clientPlaceText({ ...base, client_name: null })).toBeNull()
  })

  it('splits sessions on this machine from sessions it opened', () => {
    const s = (id: number, server_id: number) => ({ id, server_id }) as RdpSession
    const { hosted, opened } = splitSessions(2, [s(1, 2), s(2, 7), s(3, 2)])
    expect(hosted.map((x) => x.id)).toEqual([1, 3])
    expect(opened.map((x) => x.id)).toEqual([2])
  })
})

describe('shared PC hint', () => {
  const pc = {
    type: 'pc',
    os_name: 'Microsoft Windows Server 2022 Standard',
    hardware: { chassis: 'desktop' },
    users: [{}, {}, {}],
    users_count: 3,
  } as unknown as DeviceDetail
  it('flags a Windows Server desktop with several users that is typed PC', () => {
    expect(sharedPcHint(pc)).toBe('Windows Server, desktop, 3 users')
  })
  it('stays quiet otherwise', () => {
    expect(sharedPcHint({ ...pc, type: 'shared_pc' })).toBeNull()
    expect(sharedPcHint({ ...pc, os_name: 'Microsoft Windows 10 Pro' })).toBeNull()
    expect(sharedPcHint({ ...pc, hardware: { ...pc.hardware, chassis: 'rack' } })).toBeNull()
    expect(sharedPcHint({ ...pc, users: [{}] as DeviceDetail['users'], users_count: 1 })).toBeNull()
  })
})

describe('per-user totals', () => {
  it('never turns unknown values into 0', () => {
    expect(sumKnown([null, null, undefined])).toBeNull()
    expect(sumKnown([null, 1.5, 2])).toBe(3.5)
  })
  it('says what the values are averaged over', () => {
    expect(measuredOver(null)).toBe('the last minute')
    expect(measuredOver(61)).toBe('the last minute')
    expect(measuredOver(180)).toBe('the last 3 minutes')
    expect(measuredOver(1.8)).toBe('a 2-second sample')
  })
})

describe('login sources and reconnects', () => {
  const e = { source_host: null, source_ip: null, source_device_id: null, logon_type: 2, event: 'logon' as const }
  it('shows console logons as at the machine', () => {
    expect(logonSource(e)).toEqual({ kind: 'local', text: 'At the machine' })
    expect(logonSource({ ...e, logon_type: 11 })).toEqual({ kind: 'local', text: 'At the machine' })
    expect(logonSource({ ...e, logon_type: 10, event: 'logoff' })).toEqual({ kind: 'local', text: DASH })
  })
  it('shows the other machine of a remote logon', () => {
    expect(logonSource({ ...e, logon_type: 10, source_host: 'DESKTOP-1SN61KF', source_ip: '192.168.5.68', source_device_id: 5 })).toEqual({
      kind: 'remote',
      host: 'DESKTOP-1SN61KF',
      ip: '192.168.5.68',
      deviceId: 5,
    })
  })
  it('labels a reconnect', () => {
    expect(logonBadge({ event: 'logon', reconnect: true }).label).toBe('Reconnected')
    expect(logonBadge({ event: 'logon', reconnect: false }).label).toBe('Logged on')
    expect(logonBadge({ event: 'logoff', reconnect: true }).label).toBe('Logged off')
  })
  it('hides a domain that only repeats the PC name', () => {
    expect(logonDomain({ domain: 'WIN-OBU4J742GQC', hostname: 'WIN-OBU4J742GQC' })).toBeNull()
    expect(logonDomain({ domain: 'OFFICE', hostname: 'WIN-OBU4J742GQC' })).toBe('OFFICE')
  })
})

describe('audit targets', () => {
  it('names the target instead of a number', () => {
    expect(auditTarget({ target_type: 'user', target_id: 1, target_name: 'admin' })).toEqual({ text: 'Staff account: admin', linkId: null })
    expect(auditTarget({ target_type: 'device', target_id: 5, target_name: 'DESKTOP-1SN61KF' })).toEqual({
      text: 'Device: DESKTOP-1SN61KF',
      linkId: 5,
    })
    expect(auditTarget({ target_type: 'device', target_id: null, target_name: 'A', detail: { approved_ids: [9] } })).toEqual({
      text: 'Device: A',
      linkId: 9,
    })
    expect(auditTarget({ target_type: 'device', target_id: null, target_name: 'A, B', detail: { approved_ids: [9, 10] } })).toEqual({
      text: 'Devices: A, B',
      linkId: null,
    })
    expect(auditTarget({ target_type: 'branch', target_id: 3 })).toEqual({ text: 'Branch #3', linkId: null })
    expect(auditTarget({ target_type: null, target_id: null })).toBeNull()
  })
})
