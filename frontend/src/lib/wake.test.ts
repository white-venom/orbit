import { describe, expect, it } from 'vitest'
import {
  canFixWake,
  fixWakeReady,
  hibernateAfterLabel,
  isWakeRefusal,
  needsWakeConfirm,
  noSenderWarning,
  offersHibernateFix,
  readWakeFilter,
  sendersText,
  sleepKindLabel,
  sleepWarningTitle,
  WAKE_FILTERS,
  wakeStatus,
  type WakeReadiness,
} from './wake'

function readiness(p: Partial<WakeReadiness> = {}): WakeReadiness {
  return {
    state: 'yes',
    reason: 'Wake on Magic Packet is on and 4 other Orbit PCs on its network can send the wake-up',
    fix: null,
    fixable: false,
    checks: [],
    notes: [],
    network: '192.168.5.0/24',
    mac: '10:FF:E0:06:9E:85',
    card: 'Realtek PCIe GbE Family Controller',
    senders: 4,
    senders_online: 2,
    last_sleep: null,
    last_wake: null,
    hibernate_after_s: 0,
    fast_startup: false,
    as_of: '2026-10-13T10:00:00Z',
    ...p,
  }
}

describe('fix wake settings ticks', () => {
  it('needs the network-drop tick, and the signed-in-users tick when anyone is signed in', () => {
    const users = '2 people are signed in; their session will drop for a few seconds'
    expect(fixWakeReady({ confirmDrop: false, confirmUsers: true, users: null })).toBe(false)
    expect(fixWakeReady({ confirmDrop: true, confirmUsers: false, users: null })).toBe(true)
    expect(fixWakeReady({ confirmDrop: true, confirmUsers: false, users })).toBe(false)
    expect(fixWakeReady({ confirmDrop: true, confirmUsers: true, users })).toBe(true)
  })
})

describe('wake readiness', () => {
  it('asks for the extra confirm before Sleep unless Orbit can wake the PC', () => {
    expect(needsWakeConfirm(readiness())).toBe(false)
    expect(needsWakeConfirm(readiness({ state: 'no' }))).toBe(true)
    expect(needsWakeConfirm(readiness({ state: 'unknown' }))).toBe(true)
    expect(needsWakeConfirm(null)).toBe(false)
    expect(needsWakeConfirm(undefined)).toBe(false)
    expect(sleepWarningTitle(readiness({ state: 'no' }))).toBe('Orbit can’t wake this PC again')
    expect(sleepWarningTitle(readiness({ state: 'unknown' }))).toBe('Orbit may not be able to wake this PC again')
  })

  it('recognises the server’s Sleep refusal for a PC Orbit may not wake', () => {
    expect(isWakeRefusal("Orbit can't wake it again ('Wake on Magic Packet' is off on X); someone must press …")).toBe(true)
    expect(isWakeRefusal('Orbit may not be able to wake it again (Modern Standby …)')).toBe(true)
    expect(isWakeRefusal('3 users are logged in (shared PC)')).toBe(false)
    expect(isWakeRefusal(null)).toBe(false)
  })

  it('says who can send the wake-up, and warns when nobody there is on', () => {
    expect(sendersText(readiness())).toBe('4 other Orbit PCs in 192.168.5.0/24 can send the wake-up (2 on now)')
    expect(sendersText(readiness({ senders: 1, senders_online: 1 }))).toBe(
      '1 other Orbit PC in 192.168.5.0/24 can send the wake-up (1 on now)',
    )
    expect(sendersText(readiness({ senders: 0, senders_online: 0 }))).toBe('No other PC with the Orbit agent in 192.168.5.0/24')
    expect(sendersText(readiness({ network: null }))).toBe('Orbit doesn’t know this PC’s network yet')
    expect(noSenderWarning(readiness())).toBeNull()
    expect(noSenderWarning(readiness({ senders_online: 0 }))).toMatch(/is on in its network \(192\.168\.5\.0\/24\) right now/)
    expect(noSenderWarning(readiness({ senders: 0, senders_online: 0 }))).toMatch(/can’t reach that network itself/)
    expect(noSenderWarning(readiness({ network: null, senders_online: 0 }))).toBeNull()
    expect(noSenderWarning(null)).toBeNull()
  })

  it('labels the states, the filter, sleep kinds and hibernate times', () => {
    expect(wakeStatus.yes).toEqual({ kind: 'ok', label: 'Can be woken' })
    expect(wakeStatus.no.kind).toBe('crit')
    expect(WAKE_FILTERS.map((f) => f.value)).toEqual(['yes', 'no', 'unknown'])
    expect(readWakeFilter('no')).toBe('no')
    expect(readWakeFilter('maybe')).toBe('')
    expect(readWakeFilter(null)).toBe('')
    expect(sleepKindLabel('hibernate')).toBe('hibernate')
    expect(sleepKindLabel('modern_standby')).toBe('Modern Standby')
    expect(sleepKindLabel(null)).toBe('sleep')
    expect(hibernateAfterLabel(0)).toBe('Never')
    expect(hibernateAfterLabel(null)).toBe('Never')
    expect(hibernateAfterLabel(3600)).toBe('1 hour')
    expect(hibernateAfterLabel(10800)).toBe('3 hours')
    expect(hibernateAfterLabel(1200)).toBe('20 minutes')
  })

  it('offers the hibernate fix only where hibernate is a problem', () => {
    const hib = { key: 'hibernate', label: 'Hibernate after sleep', text: 'x' }
    expect(offersHibernateFix(readiness({ checks: [{ ...hib, state: 'unknown' }] }))).toBe(true)
    expect(offersHibernateFix(readiness({ checks: [{ ...hib, state: 'ok' }] }))).toBe(false)
    expect(offersHibernateFix(null)).toBe(false)
  })

  it('lets only users who manage devices and control power fix a Windows PC they control', () => {
    const all = () => true
    const pc = { state: 'approved', view_only: false, os_family: 'windows' }
    expect(canFixWake(pc, all)).toBe(true)
    expect(canFixWake(pc, (p) => p === 'power.control')).toBe(false)
    expect(canFixWake(pc, (p) => p === 'devices.manage')).toBe(false)
    expect(canFixWake({ ...pc, os_family: 'linux' }, all)).toBe(false)
    expect(canFixWake({ ...pc, view_only: true }, all)).toBe(false)
    expect(canFixWake({ ...pc, state: 'pending' }, all)).toBe(false)
  })
})
