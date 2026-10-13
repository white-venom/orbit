// Remote sessions through MeshCentral (req 7, 16): API calls, types and the small rules the "Remote" button and the
// Settings card use. A session is a time-limited guest link to one device; staff never get a MeshCentral account.
import { apiDelete, apiGet, apiPatch, apiPost } from './api'
import { formatDuration } from './format'
import { isLinux } from './status'
import type { DeviceDetail, DeviceType, Permission, RdpSession, Ts } from './types'

export type RemoteKind = 'desktop' | 'terminal' | 'files'
/** How the person at the device is told: nothing, a notice + a bar on the screen, or an Allow prompt. */
export type Consent = 'none' | 'notify' | 'prompt'

/** Device types with their own setting, plus rdp_session: one signed-in user's session (Remote → Screen). */
export const CONSENT_TYPES = ['pc', 'rdp_client', 'shared_pc', 'server', 'rdp_server', 'rdp_session', 'default'] as const
export type ConsentType = (typeof CONSENT_TYPES)[number]
/** Nobody sits at a server's console: an Allow prompt there would wait until it times out (the server refuses it). */
export const NO_PROMPT_TYPES: readonly ConsentType[] = ['server', 'rdp_server']

/** The signed-in Windows session a desktop link opens (null = the console). */
export interface RemoteTarget {
  session_id: number
  username: string
  client_name: string | null
  state: string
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
  /** The chosen user's session; null = the console. Missing from older backends. */
  session?: RemoteTarget | null
}

/** The parts of `mstsc /v:<host> /shadow:<id>` for one user's Remote Desktop session. */
export interface ShadowInfo {
  host: string
  session_id: number
  username: string
  client_name: string | null
  /** remote.control: may add /control (else view only). */
  control_allowed: boolean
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

export interface RemoteSettings {
  consent: Record<ConsentType, Consent>
  session_minutes: number
  min_minutes: number
  max_minutes: number
}

export const remoteApi = {
  /** session_id: the desktop of that signed-in Windows session instead of the console. */
  start: (deviceId: number, b: { kinds: RemoteKind[]; view_only: boolean; session_id?: number }) =>
    apiPost<RemoteSession>(`/devices/${deviceId}/remote`, b),
  /** "Shadow this session": audited on the server; Windows does the rest (mstsc /shadow). */
  shadow: (deviceId: number, sessionId: number) =>
    apiPost<ShadowInfo>(`/devices/${deviceId}/remote/shadow`, { session_id: sessionId }),
  end: (deviceId: number, shareId: string) =>
    apiDelete<void>(`/devices/${deviceId}/remote/${encodeURIComponent(shareId)}`),
  /** Super admins: logs in to MeshCentral now. */
  meshStatus: () => apiGet<MeshStatus>('/mesh/status'),
  settings: () => apiGet<RemoteSettings>('/remote/settings'),
  updateSettings: (b: { consent?: Partial<Record<ConsentType, Consent>>; session_minutes?: number }) =>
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

/** Why a remote session can't start now (shown with the disabled button), or null when it can. */
export function remoteBlocker(d: Pick<DeviceDetail, 'remote'>): string | null {
  const m = d.remote.mesh
  if (!m) return 'This Orbit server has no remote control yet'
  if (!m.linked) return m.reason ?? 'This device has no remote-control link'
  if (m.online === false) return m.reason ?? 'The device is off'
  return null
}

/** What the person at the device sees, for the session panel. `user`: a chosen user's session (they see it there). */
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

/** "Desktop — view only", "Terminal", "Desktop, files", "Desktop · pankaj's session". */
export function sessionLabel(s: Pick<RemoteSession, 'kinds' | 'view_only' | 'session'>): string {
  const names: Record<RemoteKind, string> = { desktop: 'Desktop', terminal: 'Terminal', files: 'Files' }
  const text = s.kinds.map((k, i) => (i === 0 ? names[k] : names[k].toLowerCase())).join(', ')
  const label = s.view_only ? `${text} — view only` : text
  return s.session ? `${label} · ${s.session.username}'s session` : label
}

// ---- Remote → Screen: the console or one signed-in user's session (servers and shared PCs) -----------------------

/** One entry of the Screen list in the Remote menu. */
export interface ScreenChoice {
  /** "console" or "s<session id>". */
  key: string
  /** The Windows session to open; null = the console. */
  sessionId: number | null
  /** The user name, or "Console". */
  label: string
  /** One line: who / from where / state. */
  detail: string
  /** Why it can't be opened (disconnected), else null. */
  disabled: string | null
}

const STATE_ORDER: Record<RdpSession['state'], number> = { active: 0, idle: 1, disconnected: 2 }

/** The sessions open on this machine now (d.sessions also lists the ones this PC opened elsewhere). */
function hostedSessions(d: Pick<DeviceDetail, 'id' | 'sessions'>): RdpSession[] {
  return d.sessions.filter((s) => s.server_id === d.id && !s.ended_at)
}

/** Someone signed in at the machine itself: a session without a client PC that isn't disconnected. */
function atConsole(s: RdpSession): boolean {
  return !s.client_name && s.state !== 'disconnected'
}

/** True when the Remote menu offers the Screen list: a Windows RDP server, shared PC or session host with at least
 *  one Remote Desktop user signed in. */
export function hasScreenPicker(d: Pick<DeviceDetail, 'id' | 'type' | 'sessions' | 'session_host' | 'os'>): boolean {
  if (isLinux(d)) return false
  if (d.type !== 'rdp_server' && d.type !== 'shared_pc' && !d.session_host) return false
  return hostedSessions(d).some((s) => !atConsole(s))
}

/** The console first, then each Remote Desktop user's session (active, idle, then disconnected ones, which can't be
 *  opened). Empty when the menu has no Screen list. */
export function screenChoices(
  d: Pick<DeviceDetail, 'id' | 'type' | 'sessions' | 'session_host' | 'os'>,
  noun = 'server',
): ScreenChoice[] {
  if (!hasScreenPicker(d)) return []
  const sessions = hostedSessions(d)
  const console_ = sessions.find(atConsole)
  const out: ScreenChoice[] = [
    {
      key: 'console',
      sessionId: null,
      label: 'Console',
      detail: console_
        ? `The screen at the ${noun} (${console_.username} is signed in there)`
        : `The screen at the ${noun}: the sign-in screen when nobody is signed in there`,
      disabled: null,
    },
  ]
  const users = sessions
    .filter((s) => !atConsole(s))
    .sort((a, b) => STATE_ORDER[a.state] - STATE_ORDER[b.state] || a.username.localeCompare(b.username) || a.session_id - b.session_id)
  for (const s of users) {
    const from = s.client_name ? `from ${s.client_name}` : null
    const state =
      s.state === 'idle' && s.idle_seconds ? `Idle ${formatDuration(s.idle_seconds)}` : s.state === 'idle' ? 'Idle' : s.state === 'active' ? 'Active' : 'Disconnected'
    out.push({
      key: `s${s.session_id}`,
      sessionId: s.session_id,
      label: s.username,
      detail: [from, state].filter(Boolean).join(' · '),
      disabled: s.state === 'disconnected' ? 'Disconnected: no screen until they connect again' : null,
    })
  }
  return out
}

/** The mstsc line for "Shadow this session". The host comes from Orbit (one line); anything but a host name, an IP
 *  address or a port is dropped, so nothing else can ride along. */
export function shadowCommand(host: string, sessionId: number, opts: { control: boolean; noPrompt: boolean }): string {
  const safeHost = host.replace(/[^\w.:[\]-]/g, '')
  const parts = ['mstsc', `/v:${safeHost}`, `/shadow:${Math.trunc(sessionId)}`]
  if (opts.control) parts.push('/control')
  if (opts.noPrompt) parts.push('/noConsentPrompt')
  return parts.join(' ')
}

/** Sessions whose link has not ended yet. */
export function activeSessions<T extends Pick<RemoteSession, 'expires_at'>>(list: T[], now = Date.now()): T[] {
  return list.filter((s) => Date.parse(s.expires_at) > now)
}

export const CERTIFICATE_HINT =
  'The link opens MeshCentral (mesh.orbit). If the browser warns about the certificate, this PC does not trust Orbit yet: ' +
  'admin PCs get it with the Orbit installer and -TrustRootCa.'
