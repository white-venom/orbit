import { describe, expect, it } from 'vitest'
import { DASH } from './format'
import {
  LOGON_EVENT_KINDS,
  logonBadge,
  logonEventHint,
  logonEventStatus,
  logonRangeStart,
  logonSource,
  logonTypeLabel,
} from './logons'
import type { LogonEvent } from './types'

/** A row as GET /logons returns it (the real events of 28 Sep 2026). */
function row(over: Partial<LogonEvent>): LogonEvent {
  return {
    id: 1,
    at: '2026-09-28T10:41:53Z',
    event: 'logon',
    username: 'SUJEET',
    domain: 'WIN-OBU4J742GQC',
    logon_type: 10,
    logon_type_label: 'Remote Desktop',
    source_ip: '192.168.5.68',
    source_host: 'DESKTOP-1SN61KF',
    source_device_id: 5,
    reconnect: false,
    repeat_count: 1,
    first_at: null,
    password_check: false,
    in_rdp_session: null,
    device_id: 2,
    hostname: 'WIN-OBU4J742GQC',
    branch_name: null,
    room_name: null,
    ...over,
  }
}

describe('login history rows (audit 2026-09-28)', () => {
  it('shows two reconnects 17 s apart as one row', () => {
    const e = row({ reconnect: true, repeat_count: 2, first_at: '2026-09-28T10:41:36Z' })
    expect(logonBadge(e)).toEqual({ kind: 'info', label: 'Reconnected · 2 times' })
    expect(logonEventHint(e)).toMatch(/2 times within 17 s/)
    const once = row({ reconnect: true })
    expect(logonBadge(once).label).toBe('Reconnected')
    expect(logonEventHint(once)).toMatch(/^Went back into an existing Remote Desktop session/)
    expect(logonEventHint(row({}))).toBeNull()
  })

  it('shows a password check as a quiet row, never as a login', () => {
    const e = row({
      at: '2026-09-28T04:55:41Z',
      username: 'BSM',
      logon_type: 2,
      logon_type_label: 'Console',
      source_ip: null,
      source_host: null,
      source_device_id: null,
      password_check: true,
      hostname: 'DESKTOP-1SN61KF',
    })
    const badge = logonBadge(e)
    expect(badge.label).toBe('Password check')
    expect(badge.kind).toBe('unknown') // neutral: nobody signed in
    expect(logonEventHint(e)).toMatch(/nobody signed in/)
    expect(logonSource(e)).toEqual({ kind: 'local', text: 'At the machine' })
  })

  it('shows a wrong password in an RDP session with the session PC as the source', () => {
    const e = row({
      at: '2026-09-28T06:36:08Z',
      event: 'failed',
      logon_type: 2,
      logon_type_label: 'Password prompt',
      source_ip: null,
      source_host: null,
      source_device_id: null,
      in_rdp_session: { client_name: 'DESKTOP-1SN61KF', client_ip: '192.168.5.68', client_device_id: 5 },
    })
    expect(logonBadge(e)).toEqual({ kind: 'crit', label: 'Wrong password' })
    expect(logonSource(e)).toEqual({ kind: 'session', host: 'DESKTOP-1SN61KF', ip: '192.168.5.68', deviceId: 5 })
    expect(logonEventHint(e)).toMatch(/lock screen, or in an admin prompt/)
    expect(logonTypeLabel(e)).toBe('Password prompt')
    // A real failed logon at the console keeps "At the machine".
    const console = row({ ...e, in_rdp_session: null, logon_type_label: 'Console' })
    expect(logonBadge(console).label).toBe('Failed logon')
    expect(logonSource(console)).toEqual({ kind: 'local', text: 'At the machine' })
    // In a session, but two PCs could have been it: no PC named.
    const unclear = row({ ...e, in_rdp_session: { client_name: null, client_ip: null, client_device_id: null } })
    expect(logonSource(unclear)).toEqual({ kind: 'session', host: null, ip: null, deviceId: null })
  })
})

describe('login history helpers', () => {
  it('maps every event to a status with a text label', () => {
    expect(LOGON_EVENT_KINDS).toEqual(['logon', 'logoff', 'failed', 'lock', 'unlock'])
    for (const k of LOGON_EVENT_KINDS) expect(logonEventStatus[k].label.length).toBeGreaterThan(0)
    expect(logonEventStatus.failed).toEqual({ kind: 'crit', label: 'Failed logon' })
    expect(logonEventStatus.logon.kind).toBe('info')
    expect(logonEventStatus.lock.kind).toBe('unknown')
    expect(logonEventStatus.unlock.kind).toBe('unknown')
  })

  it('labels logon types in plain English', () => {
    expect(logonTypeLabel({ logon_type: 2, logon_type_label: null })).toBe('Console')
    expect(logonTypeLabel({ logon_type: 7, logon_type_label: null })).toBe('Unlock')
    expect(logonTypeLabel({ logon_type: 10, logon_type_label: null })).toBe('Remote Desktop')
    expect(logonTypeLabel({ logon_type: 11, logon_type_label: null })).toBe('Cached')
    expect(logonTypeLabel({ logon_type: 3, logon_type_label: null })).toBe('Type 3')
    expect(logonTypeLabel({ logon_type: null, logon_type_label: null })).toBe(DASH)
    expect(logonTypeLabel({ logon_type: 10, logon_type_label: 'Remote Desktop' })).toBe('Remote Desktop')
  })

  it('computes quick range starts in India time', () => {
    const now = Date.parse('2026-09-25T10:00:00Z') // 15:30 IST
    expect(logonRangeStart('today', now)).toBe('2026-09-24T18:30:00Z')
    expect(logonRangeStart('7d', now)).toBe('2026-09-18T10:00:00Z')
    expect(logonRangeStart('30d', now)).toBe('2026-08-26T10:00:00Z')
    // 01:00 IST on the 26th is still "today" = the 26th.
    expect(logonRangeStart('today', Date.parse('2026-09-25T19:30:00Z'))).toBe('2026-09-25T18:30:00Z')
  })
})
