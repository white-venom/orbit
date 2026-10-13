import { describe, expect, it } from 'vitest'
import { ACCESS_EVENT, accessHistoryKey, accessSearchText, codeText, versionsText, type AccessEvent, type AccessHistoryItem } from './access-history'
import { matchesPending } from './pending'
import type { DeviceSummary } from './types'

const row = (over: Partial<AccessHistoryItem> = {}): AccessHistoryItem => ({
  id: 1,
  at: '2026-10-13T05:00:00Z',
  event: 'requested',
  hostname: 'DESKTOP-NEW01',
  install_code: 'Sales PCs',
  agent_version: '0.3.2',
  setup_version: '0.4.0',
  source_ip: '10.0.2.2',
  actor: 'Orbit Setup',
  note: 'Head office → Sales',
  backfilled: false,
  ...over,
})

describe('access history', () => {
  it('has a label and a colour for every event', () => {
    const events: AccessEvent[] = ['requested', 'rejoined', 'approved', 'rejected', 'retired', 'restored', 'purged', 'added']
    for (const e of events) expect(ACCESS_EVENT[e].label).toBeTruthy()
    expect(ACCESS_EVENT.approved.kind).toBe('ok')
    expect(ACCESS_EVENT.purged.kind).toBe('crit')
  })

  it('writes the versions and the code', () => {
    expect(versionsText(row())).toBe('Agent 0.3.2 · Setup 0.4.0')
    expect(versionsText(row({ setup_version: null }))).toBe('Agent 0.3.2')
    expect(versionsText(row({ agent_version: null }))).toBe('Setup 0.4.0')
    expect(versionsText(row({ agent_version: null, setup_version: null }))).toBeNull()
    expect(codeText(row())).toBe('Sales PCs')
    // Orbit Setup without a code (the install code switch is off) says so; an admin action has no code at all.
    expect(codeText(row({ install_code: null }))).toBe('No code')
    expect(codeText(row({ install_code: null, actor: 'Orbit agent' }))).toBeNull()
    expect(codeText(row({ install_code: null, event: 'approved', actor: 'admin' }))).toBeNull()
  })

  it('searches every visible value and marks older records', () => {
    const text = accessSearchText(row({ backfilled: true }))
    for (const w of ['asked to join', 'sales pcs', '0.3.2', '0.4.0', '10.0.2.2', 'orbit setup', 'head office', 'from older records'])
      expect(text).toContain(w)
    expect(accessSearchText(row({ note: null }))).not.toContain('null')
  })

  it('keeps the history under the device query, so a device refresh refreshes it', () => {
    expect(accessHistoryKey(7).slice(0, 2)).toEqual(['device', 7])
  })

  it('lets the Pending search find a request by its code name and versions', () => {
    const d = { id: 1, hostname: 'PC-1', type: 'pc', request_code: 'Sales PCs', request_agent_version: '0.3.2', request_setup_version: '0.4.0' } as DeviceSummary
    expect(matchesPending(d, 'sales pcs')).toBe(true)
    expect(matchesPending(d, '0.3.2')).toBe(true)
    expect(matchesPending(d, 'setup 0.4.0')).toBe(true)
    expect(matchesPending(d, 'marketing')).toBe(false)
  })
})
