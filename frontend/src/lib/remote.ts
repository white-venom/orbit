// Remote sessions through MeshCentral (req 7, 16): API calls, types and the small rules the "Remote" button and the
// Settings card use. A session is a time-limited guest link to one device; staff never get a MeshCentral account.
import { apiDelete, apiGet, apiPatch, apiPost } from './api'
import type { DeviceDetail, DeviceType, Permission, Ts } from './types'

export type RemoteKind = 'desktop' | 'terminal' | 'files'
/** How the person at the device is told: nothing, a notice + a bar on the screen, or an Allow prompt. */
export type Consent = 'none' | 'notify' | 'prompt'

export const CONSENT_TYPES = ['pc', 'rdp_client', 'shared_pc', 'server', 'rdp_server', 'default'] as const
export type ConsentType = (typeof CONSENT_TYPES)[number]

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
  start: (deviceId: number, b: { kinds: RemoteKind[]; view_only: boolean }) =>
    apiPost<RemoteSession>(`/devices/${deviceId}/remote`, b),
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

/** What the person at the device sees, for the session panel. */
export function consentText(consent: Consent, noun = 'PC'): string {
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
  default: 'Other devices',
}

/** "Desktop — view only", "Terminal", "Desktop, files". */
export function sessionLabel(s: Pick<RemoteSession, 'kinds' | 'view_only'>): string {
  const names: Record<RemoteKind, string> = { desktop: 'Desktop', terminal: 'Terminal', files: 'Files' }
  const text = s.kinds.map((k, i) => (i === 0 ? names[k] : names[k].toLowerCase())).join(', ')
  return s.view_only ? `${text} — view only` : text
}

/** Sessions whose link has not ended yet. */
export function activeSessions<T extends Pick<RemoteSession, 'expires_at'>>(list: T[], now = Date.now()): T[] {
  return list.filter((s) => Date.parse(s.expires_at) > now)
}

export const CERTIFICATE_HINT =
  'The link opens MeshCentral (mesh.orbit). If the browser warns about the certificate, this PC does not trust Orbit yet: ' +
  'admin PCs get it with the Orbit installer and -TrustRootCa.'
