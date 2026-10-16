// Remote sessions through MeshCentral (req 7, 16): API calls, types and the small rules the "Remote" button and the
// Settings card use. A session is a time-limited guest link to one device; staff never get a MeshCentral account.
import { apiDelete, apiGet, apiPatch, apiPost } from './api'
import { formatDuration } from './format'
import { isLinux } from './status'
import type { DeviceDetail, DeviceType, Permission, SessionState, Ts } from './types'

export type RemoteKind = 'desktop' | 'terminal' | 'files'
/** How the person at the device is told: nothing, a notice + a bar on the screen, or an Allow prompt. */
export type Consent = 'none' | 'notify' | 'prompt'

/** Device types with their own setting, plus rdp_session: one signed-in user's session (Remote → Screen). */
export const CONSENT_TYPES = ['pc', 'rdp_client', 'shared_pc', 'server', 'rdp_server', 'rdp_session', 'default'] as const
export type ConsentType = (typeof CONSENT_TYPES)[number]
/** Nobody sits at a server's console: an Allow prompt there would wait until it times out (the server refuses it). */
export const NO_PROMPT_TYPES: readonly ConsentType[] = ['server', 'rdp_server']

/** The signed-in Windows session a desktop link asks for (null = the console). */
export interface RemoteTarget {
  session_id: number
  username: string
  client_name: string | null
  state: string
  station?: string | null
}

export interface RemoteSession {
  /** The guest link: open it now. Orbit never stores it. */
  url: string
  /** The link, and any session through it, end then. */
  expires_at: Ts
  share_id: string | null
  consent: Consent
  kinds: RemoteKind[]
  view_only: boolean
  minutes: number
  /** The user's session the desktop asked for; null = the console. Missing from older backends. */
  session?: RemoteTarget | null
  /** A desktop someone already views on this machine, which this link joins ("pankaj's session (3)"). */
  joined?: string | null
  /** Several people work on this machine: the desktop always tells (at least a notice and the bar). */
  multi_user?: boolean
}

/** "Shadow this session": the mstsc command the server built, and what this user may add to it. */
export interface ShadowInfo {
  command: string
  host: string
  session_id: number
  username: string
  client_name: string | null
  control: boolean
  no_consent_prompt: boolean
  /** remote.control: may add /control (else view only). */
  control_allowed: boolean
  /** remote.control, and users' sessions not set to "Ask first": may add /noConsentPrompt. */
  no_prompt_allowed: boolean
}

/** Can the desktop ask for one user's session here (MeshCentral's version tested, Orbit's add-on installed)? */
export interface SessionView {
  ready: boolean
  version: string | null
  tested_versions: string[]
  reason: string | null
}

export interface MeshStatus {
  configured: boolean
  reachable: boolean
  message: string
  nodes: number
  online: number
  checked_at: Ts | null
  user: string | null
  groups: string | null
  demo: boolean
  last_sync_at: Ts | null
  last_sync_error: string | null
  devices_linked: number
}

/** Who must ask the person at the PC before its files open (request 99). */
export type FilesAsk = 'nobody' | 'staff' | 'everyone'
export type FilesMode = 'prompt' | 'notify'

/** Settings → Remote "File access" (request 99). Off by default (ask: nobody). */
export interface FilesAccess {
  ask: FilesAsk
  mode: FilesMode
  /** A message on the PC when IT copies a file off it (PCs and RDP-connected PCs with Windows). */
  copy_notice: boolean
}

export const FILES_ASK_LABELS: Record<FilesAsk, string> = {
  nobody: 'Nobody (the device types above decide)',
  staff: "Staff (super admins don't ask)",
  everyone: 'Everyone, super admins too',
}

export const FILES_MODE_LABELS: Record<FilesMode, string> = {
  prompt: 'Ask: the person clicks Allow or Deny',
  notify: 'Only a notice and the bar',
}

export interface RemoteSettings {
  consent: Record<ConsentType, Consent>
  session_minutes: number
  min_minutes: number
  max_minutes: number
  /** Older servers don't send it. */
  files?: FilesAccess
  /** An Allow prompt nobody answers is denied after this many seconds (MeshCentral's consentTimeout). */
  consent_timeout_seconds?: number
}

export const remoteApi = {
  /** session_id + session_user: the desktop asks for that signed-in Windows session instead of the console. */
  start: (deviceId: number, b: { kinds: RemoteKind[]; view_only: boolean; session_id?: number; session_user?: string }) =>
    apiPost<RemoteSession>(`/devices/${deviceId}/remote`, b),
  /** "Shadow this session": the server builds the command with the flags it allows, and audits it. */
  shadow: (deviceId: number, b: { session_id: number; session_user: string; control?: boolean; no_consent_prompt?: boolean }) =>
    apiPost<ShadowInfo>(`/devices/${deviceId}/remote/shadow`, b),
  sessionView: () => apiGet<SessionView>('/remote/session-view'),
  end: (deviceId: number, shareId: string) =>
    apiDelete<void>(`/devices/${deviceId}/remote/${encodeURIComponent(shareId)}`),
  /** Super admins: logs in to MeshCentral now. */
  meshStatus: () => apiGet<MeshStatus>('/mesh/status'),
  settings: () => apiGet<RemoteSettings>('/remote/settings'),
  updateSettings: (b: {
    consent?: Partial<Record<ConsentType, Consent>>
    session_minutes?: number
    files?: Partial<FilesAccess>
  }) =>
    apiPatch<RemoteSettings>('/remote/settings', b),
}

export interface RemoteOption {
  key: 'desktop' | 'desktop-view' | 'terminal' | 'files'
  label: string
  /** One line under the label in the menu. */
  hint: string
  kinds: RemoteKind[]
  viewOnly: boolean
}

export const REMOTE_OPTIONS: RemoteOption[] = [
  { key: 'desktop', label: 'Desktop', hint: 'See the screen and use its mouse and keyboard', kinds: ['desktop'], viewOnly: false },
  { key: 'desktop-view', label: 'Desktop — view only', hint: 'See the screen without controlling it', kinds: ['desktop'], viewOnly: true },
  { key: 'terminal', label: 'Terminal', hint: 'A command prompt on the device', kinds: ['terminal'], viewOnly: false },
  { key: 'files', label: 'Files', hint: 'Browse, download and upload files', kinds: ['files'], viewOnly: false },
]

/** The menu entries this user may use (the server enforces the same: remote.view = view-only desktop only). */
export function remoteOptions(can: (p: Permission) => boolean): RemoteOption[] {
  if (can('remote.control')) return REMOTE_OPTIONS
  if (can('remote.view')) return REMOTE_OPTIONS.filter((o) => o.viewOnly)
  return []
}

/** Device types remote control never applies to (no Windows agent): the button is not shown for them. */
const NO_REMOTE: DeviceType[] = ['switch', 'printer', 'firewall', 'other', 'unknown']

export function remoteApplies(d: Pick<DeviceDetail, 'type'>): boolean {
  return !NO_REMOTE.includes(d.type)
}

/** Why a remote session can't start now (shown with the disabled button), or null when it can. A broken link (T7,
 *  lib/remote-link.ts) says why in the backend's words, e.g. "MeshCentral doesn't know this PC's MeshCentral agent". */
export function remoteBlocker(d: Pick<DeviceDetail, 'remote'> & Partial<Pick<DeviceDetail, 'remote_link'>>): string | null {
  const m = d.remote.mesh
  if (!m) return 'This Orbit server has no remote control yet'
  const link = d.remote_link
  const broken = link && link.applies && link.broken && link.reason ? link.reason : null
  if (broken && link?.state !== 'offline') return broken
  if (!m.linked) return m.reason ?? 'This device has no remote-control link'
  if (m.online === false) return broken ?? m.reason ?? 'The device is off'
  return null
}

/** What the person at the device sees, for the session panel. `user`: the user's session asked for (they see it
 *  there). */
export function consentText(consent: Consent, noun = 'PC', user?: string | null): string {
  if (user) {
    switch (consent) {
      case 'none':
        return `${user} isn't told about this session.`
      case 'notify':
        return `${user} sees a notice, and a bar at the top of their session while you're connected.`
      case 'prompt':
        return `${user} must click Allow first, in their session. It fails if they don't answer.`
    }
  }
  switch (consent) {
    case 'none':
      return `Nobody at the ${noun} is told about this session.`
    case 'notify':
      return `The person at the ${noun} sees a notice, and a bar at the top of the screen while you're connected.`
    case 'prompt':
      return `The person at the ${noun} must click Allow first. The session fails if nobody is there.`
  }
}

/** One line per consent mode for the Settings card. */
export const CONSENT_LABELS: Record<Consent, { label: string; help: string }> = {
  none: { label: 'No notice', help: 'Nothing on the screen. For servers nobody sits at.' },
  notify: { label: 'Notice and bar', help: 'A notice when you connect and a bar on the screen while connected.' },
  prompt: { label: 'Ask first', help: 'The person must click Allow. Fails when nobody is at the device.' },
}

export const CONSENT_TYPE_LABELS: Record<ConsentType, string> = {
  pc: 'PCs',
  rdp_client: 'RDP-connected PCs',
  shared_pc: 'Shared PCs',
  server: 'Servers',
  rdp_server: 'RDP servers',
  rdp_session: "Remote Desktop users' sessions",
  default: 'Other devices',
}

/** "Desktop — view only", "Terminal", "Desktop, files", "Desktop · asked for pankaj's session". */
export function sessionLabel(s: Pick<RemoteSession, 'kinds' | 'view_only' | 'session'>): string {
  const names: Record<RemoteKind, string> = { desktop: 'Desktop', terminal: 'Terminal', files: 'Files' }
  const text = s.kinds.map((k, i) => (i === 0 ? names[k] : names[k].toLowerCase())).join(', ')
  const label = s.view_only ? `${text} — view only` : text
  return s.session ? `${label} · asked for ${s.session.username}'s session` : label
}

// ---- Remote → Screen: the console or one signed-in user's session (servers and shared PCs) -----------------------

/** One entry of the Screen list in the Remote menu. */
export interface ScreenChoice {
  /** "console" or "s<session id>". */
  key: string
  /** The Windows session to ask for; null = the console. */
  sessionId: number | null
  /** The user name (sent with the session id, so the server can tell the list changed), or null for the console. */
  username: string | null
  /** The user name, or "Console". */
  label: string
  /** One line: who / from where / state. */
  detail: string
  /** Why it can't be opened (disconnected), else null. */
  disabled: string | null
}

/** One signed-in session, from the live user list (preferred: it has the station) or the RDP session list. */
interface HostSession {
  session_id: number
  username: string
  state: SessionState
  client_name: string | null
  idle_seconds: number | null
  station?: string | null
}

type HostDevice = Pick<DeviceDetail, 'id' | 'type' | 'sessions' | 'session_host' | 'os' | 'users' | 'users_totals'>

const STATE_ORDER: Record<SessionState, number> = { active: 0, idle: 1, disconnected: 2 }

/** The sessions on this machine now: the live user list when fresh, else the RDP session list (which also holds the
 *  sessions this PC opened elsewhere). */
function hostSessions(d: HostDevice): HostSession[] {
  if (d.users_totals && d.users) return d.users
  return d.sessions.filter((s) => s.server_id === d.id && !s.ended_at)
}

/** The machine's own screen: the "Console" station; without a station (older data), Windows' first interactive
 *  session (1) when it has no Remote Desktop client. Sessions without a client name are users otherwise. */
export function isConsoleSession(s: Pick<HostSession, 'session_id' | 'client_name' | 'station'>): boolean {
  const station = (s.station ?? '').trim().toLowerCase()
  if (station) return station === 'console'
  return s.session_id === 1 && !s.client_name
}

/** True when the Remote menu offers the Screen list: a Windows RDP server, shared PC or session host with at least
 *  one user signed in besides the console. */
export function hasScreenPicker(d: HostDevice): boolean {
  if (isLinux(d)) return false
  if (d.type !== 'rdp_server' && d.type !== 'shared_pc' && !d.session_host) return false
  return hostSessions(d).some((s) => !isConsoleSession(s))
}

/** The console first, then each user's session (active, idle, then disconnected ones, which can't be opened). Empty
 *  when the menu has no Screen list. */
export function screenChoices(d: HostDevice, noun = 'server'): ScreenChoice[] {
  if (!hasScreenPicker(d)) return []
  const sessions = hostSessions(d)
  const atConsole = sessions.find((s) => isConsoleSession(s) && s.state !== 'disconnected')
  const out: ScreenChoice[] = [
    {
      key: 'console',
      sessionId: null,
      username: null,
      label: 'Console',
      detail: atConsole
        ? `The screen at the ${noun} (${atConsole.username} is signed in there)`
        : `The screen at the ${noun}: the sign-in screen when nobody is signed in there`,
      disabled: null,
    },
  ]
  const users = sessions
    .filter((s) => !isConsoleSession(s))
    .sort((a, b) => STATE_ORDER[a.state] - STATE_ORDER[b.state] || a.username.localeCompare(b.username) || a.session_id - b.session_id)
  for (const s of users) {
    const from = s.client_name ? `from ${s.client_name}` : 'client unknown'
    const state =
      s.state === 'idle' && s.idle_seconds ? `Idle ${formatDuration(s.idle_seconds)}` : s.state === 'idle' ? 'Idle' : s.state === 'active' ? 'Active' : 'Disconnected'
    out.push({
      key: `s${s.session_id}`,
      sessionId: s.session_id,
      username: s.username,
      label: s.username,
      detail: `${from} · ${state}`,
      disabled: s.state === 'disconnected' ? 'Disconnected: no screen until they connect again' : null,
    })
  }
  return out
}

/** Sessions whose link has not ended yet. */
export function activeSessions<T extends Pick<RemoteSession, 'expires_at'>>(list: T[], now = Date.now()): T[] {
  return list.filter((s) => Date.parse(s.expires_at) > now)
}

export const CERTIFICATE_HINT =
  'The link opens MeshCentral (mesh.orbit). If the browser warns about the certificate, this PC does not trust Orbit yet: ' +
  'admin PCs get it with the Orbit installer and -TrustRootCa.'
