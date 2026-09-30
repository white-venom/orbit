import { describe, expect, it } from 'vitest'
import {
  activeSessions,
  CONSENT_TYPE_LABELS,
  CONSENT_TYPES,
  consentText,
  remoteApplies,
  remoteBlocker,
  remoteOptions,
  sessionLabel,
} from './remote'
import type { MeshLink, Permission } from './types'

const rights = (...ps: Permission[]) => (p: Permission) => ps.includes(p)
const link = (m: Partial<MeshLink> | undefined) => ({
  remote: {
    mesh_node_id: 'node//x',
    rdp_address: null,
    mesh: m === undefined ? undefined : { linked: true, node_seen: true, online: true, reason: null, ...m },
  },
})

describe('remote session helpers', () => {
  it('offers only what the rights allow: view-only desktop for remote.view, everything for remote.control', () => {
    expect(remoteOptions(rights()).map((o) => o.key)).toEqual([])
    expect(remoteOptions(rights('remote.view')).map((o) => o.key)).toEqual(['desktop-view'])
    expect(remoteOptions(rights('remote.view')).every((o) => o.viewOnly && o.kinds.join() === 'desktop')).toBe(true)
    expect(remoteOptions(rights('remote.control')).map((o) => o.key)).toEqual(['desktop', 'desktop-view', 'terminal', 'files'])
    expect(remoteOptions(rights('remote.view', 'remote.control'))).toHaveLength(4)
  })

  it('says why a session cannot start', () => {
    expect(remoteBlocker(link({}))).toBeNull()
    expect(remoteBlocker(link({ node_seen: false, online: null, reason: "MeshCentral hasn't seen this PC yet" }))).toBeNull()
    expect(remoteBlocker(link({ online: false, reason: 'The PC is off' }))).toBe('The PC is off')
    const old = "This PC's Orbit agent is older than 0.2.1: update it to link remote control"
    expect(remoteBlocker(link({ linked: false, node_seen: false, online: null, reason: old }))).toBe(old)
    expect(remoteBlocker(link(undefined))).toMatch(/no remote control/)
  })

  it('leaves out devices without a Windows agent', () => {
    expect(remoteApplies({ type: 'pc' })).toBe(true)
    expect(remoteApplies({ type: 'rdp_server' })).toBe(true)
    expect(remoteApplies({ type: 'switch' })).toBe(false)
    expect(remoteApplies({ type: 'printer' })).toBe(false)
  })

  it('names sessions and what the person at the device sees', () => {
    expect(sessionLabel({ kinds: ['desktop'], view_only: true })).toBe('Desktop — view only')
    expect(sessionLabel({ kinds: ['desktop', 'files'], view_only: false })).toBe('Desktop, files')
    expect(consentText('notify')).toMatch(/notice, and a bar/)
    expect(consentText('prompt', 'server')).toMatch(/at the server must click Allow/)
    expect(consentText('none')).toMatch(/Nobody/)
  })

  it('drops sessions whose link has ended', () => {
    const now = Date.parse('2026-09-30T10:00:00Z')
    const list = [{ expires_at: '2026-09-30T10:45:00Z' }, { expires_at: '2026-09-30T09:59:00Z' }]
    expect(activeSessions(list, now)).toEqual([{ expires_at: '2026-09-30T10:45:00Z' }])
  })

  it('has a label for every consent setting', () => {
    expect(CONSENT_TYPES.map((t) => CONSENT_TYPE_LABELS[t]).every(Boolean)).toBe(true)
  })
})
