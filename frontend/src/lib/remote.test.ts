import { describe, expect, it } from 'vitest'
import {
  activeSessions,
  CONSENT_TYPE_LABELS,
  CONSENT_TYPES,
  consentText,
  hasScreenPicker,
  isConsoleSession,
  NO_PROMPT_TYPES,
  remoteApplies,
  remoteBlocker,
  remoteOptions,
  screenChoices,
  sessionLabel,
} from './remote'
import type { DeviceUser, MeshLink, Permission, RdpSession } from './types'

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
const U = (u: Partial<DeviceUser>): DeviceUser => ({
  session_id: 1,
  username: 'user',
  domain: null,
  state: 'active',
  logon_at: null,
  idle_seconds: null,
  client_name: null,
  client_ip: null,
  client_device_id: null,
  client_branch_name: null,
  client_room_name: null,
  cpu_pct: null,
  mem_mb: null,
  mem_pct: null,
  process_count: null,
  disk_read_bps: null,
  disk_write_bps: null,
  gpu_pct: null,
  connections: null,
  top_apps: [],
  ...u,
})
type Host = Parameters<typeof screenChoices>[0]
const WINDOWS = { name: 'Windows Server 2022', version: null, build: null, install_date: null, last_boot_at: null }
const host = (h: Partial<Host>): Host => ({
  id: 7,
  type: 'rdp_server',
  sessions: [],
  session_host: true,
  os: WINDOWS,
  users: [],
  users_totals: null,
  ...h,
})
const TOTALS = { cpu_count: 8, mem_total_mb: 32768, gpu_available: false, collected_at: '2026-10-13T05:00:00Z', cpu_window_s: 60 }

describe("Remote → Screen (one user's session)", () => {
  // The RDP session list (no station): session 1 without a client is the console.
  const sessions = [
    S({ session_id: 1, username: 'admin' }),
    S({ session_id: 4, username: 'ravi', state: 'disconnected' }),
    S({ session_id: 3, username: 'pankaj', client_name: 'BR1-R1-PC01' }),
    S({ session_id: 5, username: 'amit', state: 'idle', idle_seconds: 720, client_name: 'BR2-PC03' }),
    S({ session_id: 9, username: 'other', server_id: 99, client_name: 'X' }), // a session this machine opened elsewhere
    S({ session_id: 8, username: 'gone', client_name: 'Y', ended_at: '2026-10-13T05:00:00Z' }),
  ]

  it('lists the console, then each user (active, idle, disconnected)', () => {
    const list = screenChoices(host({ sessions }))
    expect(list.map((c) => c.key)).toEqual(['console', 's3', 's5', 's4'])
    expect(list[0]).toMatchObject({ sessionId: null, username: null, label: 'Console', disabled: null })
    expect(list[0].detail).toBe('The screen at the server (admin is signed in there)')
    expect(list[1]).toMatchObject({ sessionId: 3, username: 'pankaj', detail: 'from BR1-R1-PC01 · Active', disabled: null })
    expect(list[2].detail).toBe('from BR2-PC03 · Idle 12m')
    expect(list[3]).toMatchObject({ sessionId: 4, label: 'ravi', detail: 'client unknown · Disconnected' })
    expect(list[3].disabled).toBe('Disconnected: no screen until they connect again')
    const nobody = screenChoices(host({ type: 'shared_pc', sessions: sessions.slice(2, 3) }), 'PC')
    expect(nobody[0].detail).toBe('The screen at the PC: the sign-in screen when nobody is signed in there')
  })

  it('prefers the live user list: the Console station is the console, a user without a client name is a user', () => {
    const users = [
      U({ session_id: 2, username: 'desk', station: 'Console' }),
      U({ session_id: 1, username: 'kiosk', station: 'RDP-Tcp#0' }), // session 1 but over Remote Desktop
      U({ session_id: 3, username: 'pankaj', station: 'RDP-Tcp#3', client_name: 'BR1-R1-PC01' }),
    ]
    const list = screenChoices(host({ users, users_totals: TOTALS, sessions: [S({ session_id: 7, username: 'old', client_name: 'Z' })] }))
    expect(list.map((c) => c.key)).toEqual(['console', 's1', 's3'])
    expect(list[0].detail).toBe('The screen at the server (desk is signed in there)')
    expect(list[1]).toMatchObject({ username: 'kiosk', detail: 'client unknown · Active' })
  })

  it('shows the list only on Windows hosts with users besides the console', () => {
    expect(hasScreenPicker(host({ sessions }))).toBe(true)
    expect(hasScreenPicker(host({ sessions: [S({ username: 'admin' })] }))).toBe(false) // only the console user
    expect(hasScreenPicker(host({ users: [U({ station: 'Console' })], users_totals: TOTALS, sessions }))).toBe(false)
    expect(hasScreenPicker(host({ sessions: [] }))).toBe(false)
    expect(hasScreenPicker(host({ type: 'pc', session_host: false, sessions }))).toBe(false)
    expect(hasScreenPicker(host({ type: 'pc', session_host: true, sessions }))).toBe(true)
    expect(hasScreenPicker(host({ sessions, os: { ...WINDOWS, name: 'Ubuntu 24.04', family: 'linux' } }))).toBe(false)
    expect(screenChoices(host({ sessions: [] }))).toEqual([])
  })

  it('tells the console by station, or by session 1 without a client', () => {
    expect(isConsoleSession({ session_id: 5, client_name: null, station: 'Console' })).toBe(true)
    expect(isConsoleSession({ session_id: 1, client_name: null, station: 'RDP-Tcp#0' })).toBe(false)
    expect(isConsoleSession({ session_id: 1, client_name: null })).toBe(true)
    expect(isConsoleSession({ session_id: 1, client_name: 'PC9' })).toBe(false)
    expect(isConsoleSession({ session_id: 2, client_name: null, station: null })).toBe(false)
  })

  it('names the requested session and who is told', () => {
    const session = { session_id: 3, username: 'pankaj', client_name: 'BR1-R1-PC01', state: 'active' }
    expect(sessionLabel({ kinds: ['desktop'], view_only: false, session })).toBe("Desktop · asked for pankaj's session")
    expect(sessionLabel({ kinds: ['desktop'], view_only: true, session: null })).toBe('Desktop — view only')
    expect(consentText('notify', 'server', 'pankaj')).toBe("pankaj sees a notice, and a bar at the top of their session while you're connected.")
    expect(consentText('prompt', 'server', 'pankaj')).toMatch(/^pankaj must click Allow first, in their session/)
    expect(consentText('none', 'server', 'pankaj')).toBe("pankaj isn't told about this session.")
    expect(consentText('none', 'server', null)).toBe('Nobody at the server is told about this session.')
  })
})

