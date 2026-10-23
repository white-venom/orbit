import { afterEach, describe, expect, it } from 'vitest'
import {
  SECTIONS,
  doorSummary,
  formatOpen,
  matchSections,
  parseOpen,
  readStoredOpen,
  remoteSummary,
  resolveOpen,
  retentionSummary,
  signInSummary,
  uninstallSummary,
  visibleSections,
  writeStoredOpen,
} from './settings-sections'

afterEach(() => localStorage.clear())

describe('which sections a person gets', () => {
  it('staff: account, theme, password only; 2-step only while it is on', () => {
    expect(visibleSections(false, false).map((s) => s.id)).toEqual(['account', 'theme', 'password'])
    expect(visibleSections(false, true).map((s) => s.id)).toContain('2fa')
  })
  it('super admins get all of them', () => {
    expect(visibleSections(true, false)).toHaveLength(SECTIONS.length)
  })
})

describe('the open sections in the URL', () => {
  it('reads known ids only, once each', () => {
    expect(parseOpen('door,nope,door,uninstall')).toEqual(['door', 'uninstall'])
    expect(parseOpen(null)).toBeNull()
    expect(parseOpen('')).toEqual([])
    expect(formatOpen(['door', 'uninstall'])).toBe('door,uninstall')
  })
  it('the URL wins over the last choice, and an empty open= means all closed', () => {
    const v = visibleSections(true, false)
    expect(resolveOpen('uninstall', ['door'], v)).toEqual(['uninstall'])
    expect(resolveOpen('', ['door'], v)).toEqual([])
    expect(resolveOpen(null, ['door'], v)).toEqual(['door'])
    expect(resolveOpen(null, [], v)).toEqual([])
  })
  it('drops sections the person does not get', () => {
    expect(resolveOpen('door,password', [], visibleSections(false, false))).toEqual(['password'])
  })
  it('remembers the last choice per browser', () => {
    writeStoredOpen(['signin', 'door'])
    expect(readStoredOpen()).toEqual(['signin', 'door'])
  })
})

describe('search', () => {
  const all = visibleSections(true, false)
  it('matches titles and setting names', () => {
    expect(matchSections('door', all).map((s) => s.id)).toEqual(['door'])
    expect(matchSections('remember', all).map((s) => s.id)).toEqual(['signin'])
    expect(matchSections('one-time code', all).map((s) => s.id)).toEqual(['uninstall'])
  })
  it('needs every word, and an empty search shows all', () => {
    expect(matchSections('data days', all).map((s) => s.id)).toEqual(['retention'])
    expect(matchSections('  ', all)).toHaveLength(all.length)
    expect(matchSections('zzz', all)).toEqual([])
  })
})

describe('the one-line states', () => {
  it('say On / Off', () => {
    expect(uninstallSummary(true)).toBe('Uninstall without approval: On')
    expect(uninstallSummary(false)).toBe('Uninstall without approval: Off')
    expect(doorSummary(false)).toBe('Outside door: Off')
    expect(doorSummary(undefined)).toBe('Loading…')
    expect(signInSummary(true)).toBe('Remember me: Offered')
    expect(remoteSummary({ session_minutes: 60 })).toBe('Remote links last 60 min')
  })
  it('data kept: one number or a range', () => {
    expect(retentionSummary({ kinds: [{ days: 90 }, { days: 90 }] })).toBe('History kept 90 days')
    expect(retentionSummary({ kinds: [{ days: 30 }, { days: 365 }] })).toBe('History kept 30 to 365 days')
  })
})
