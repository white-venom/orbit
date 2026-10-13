import { describe, expect, it } from 'vitest'
import {
  activeSessions,
  CONSENT_TYPE_LABELS,
  CONSENT_TYPES,
  consentText,
  hasScreenPicker,
  NO_PROMPT_TYPES,
  remoteApplies,
  remoteBlocker,
  remoteOptions,
  screenChoices,
  sessionLabel,
  shadowCommand,
} from './remote'
import type { MeshLink, Permission, RdpSession } from './types'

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
    expect(CONSENT_TYPE_LABELS.rdp_session).toBe("Remote Desktop users' sessions")
    expect(NO_PROMPT_TYPES).toEqual(['server', 'rdp_server'])
  })
})

const S = (s: Partial<RdpSession>): RdpSession => ({
  id: s.session_id ?? 1,
  server_id: 7,
  server_name: 'WIN-RDP',
  session_id: 1,
  username: 'user',
  state: 'active',
  client_name: null,
  client_ip: null,
  client_device_id: null,
  client_branch_name: null,
  client_room_name: null,
  logon_at: '2026-10-13T04:00:00Z',
  idle_seconds: null,
  ended_at: null,
  processes: [],
  ...s,
})
type Host = Parameters<typeof screenChoices>[0]
const host = (h: Partial<Host>): Host => ({ id: 7, type: 'rdp_server', sessions: [], session_host: true, os: { name: 'Windows Server 2022', version: null, build: null, install_date: null, last_boot_at: null }, ...h })

describe("Remote → Screen (one user's session)", () => {
  const sessions = [
    S({ session_id: 1, username: 'admin' }), // signed in at the console
    S({ session_id: 4, username: 'ravi', state: 'disconnected' }),
    S({ session_id: 3, username: 'pankaj', client_name: 'BR1-R1-PC01' }),
    S({ session_id: 5, username: 'amit', state: 'idle', idle_seconds: 720, client_name: 'BR2-PC03' }),
    S({ session_id: 9, username: 'other', server_id: 99, client_name: 'X' }), // a session this machine opened elsewhere
    S({ session_id: 8, username: 'gone', client_name: 'Y', ended_at: '2026-10-13T05:00:00Z' }),
  ]

  it('lists the console, then each Remote Desktop user (active, idle, disconnected)', () => {
    const list = screenChoices(host({ sessions }))
    expect(list.map((c) => c.key)).toEqual(['console', 's3', 's5', 's4'])
    expect(list[0]).toMatchObject({ sessionId: null, label: 'Console', disabled: null })
    expect(list[0].detail).toBe('The screen at the server (admin is signed in there)')
    expect(list[1]).toMatchObject({ sessionId: 3, label: 'pankaj', detail: 'from BR1-R1-PC01 · Active', disabled: null })
    expect(list[2].detail).toBe('from BR2-PC03 · Idle 12m')
    expect(list[3]).toMatchObject({ sessionId: 4, label: 'ravi', disabled: 'Disconnected: no screen until they connect again' })
    const nobody = screenChoices(host({ type: 'shared_pc', sessions: sessions.slice(2, 3) }), 'PC')
    expect(nobody[0].detail).toBe('The screen at the PC: the sign-in screen when nobody is signed in there')
  })

  it('shows the list only on Windows hosts with Remote Desktop users', () => {
    expect(hasScreenPicker(host({ sessions }))).toBe(true)
    expect(hasScreenPicker(host({ sessions: [S({ username: 'admin' })] }))).toBe(false) // only the console user
    expect(hasScreenPicker(host({ sessions: [] }))).toBe(false)
    expect(hasScreenPicker(host({ type: 'pc', session_host: false, sessions }))).toBe(false)
    expect(hasScreenPicker(host({ type: 'pc', session_host: true, sessions }))).toBe(true)
    expect(hasScreenPicker(host({ sessions, os: { ...host({}).os, name: 'Ubuntu 24.04', family: 'linux' } }))).toBe(false)
    expect(screenChoices(host({ sessions: [] }))).toEqual([])
  })

  it('builds the shadow command with only what is asked, and a clean host', () => {
    expect(shadowCommand('192.168.5.10', 3, { control: false, noPrompt: false })).toBe('mstsc /v:192.168.5.10 /shadow:3')
    expect(shadowCommand('rdp01:3390', 3, { control: true, noPrompt: true })).toBe('mstsc /v:rdp01:3390 /shadow:3 /control /noConsentPrompt')
    expect(shadowCommand('srv & del x', 2, { control: false, noPrompt: false })).toBe('mstsc /v:srvdelx /shadow:2')
  })

  it('names the chosen session and who is told', () => {
    const session = { session_id: 3, username: 'pankaj', client_name: 'BR1-R1-PC01', state: 'active' }
    expect(sessionLabel({ kinds: ['desktop'], view_only: false, session })).toBe("Desktop · pankaj's session")
    expect(sessionLabel({ kinds: ['desktop'], view_only: true, session: null })).toBe('Desktop — view only')
    expect(consentText('notify', 'server', 'pankaj')).toBe("pankaj sees a notice, and a bar at the top of their session while you're connected.")
    expect(consentText('prompt', 'server', 'pankaj')).toMatch(/^pankaj must click Allow first, in their session/)
    expect(consentText('none', 'server', 'pankaj')).toBe("pankaj isn't told about this session.")
    expect(consentText('none', 'server', null)).toBe('Nobody at the server is told about this session.')
  })
})
