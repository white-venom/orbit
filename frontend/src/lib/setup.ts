// Orbit Setup (Phase 2b): install codes, the public /get page and the PC's details (alias, user, consent).
// Types for /api/install-codes and /api/setup/*, the API calls, and the pure helpers behind the pages.
import { apiGet, apiPatch, apiPost } from './api'
import { absoluteTime } from './format'
import { linkUrl } from './install-agent'
import type { StatusView } from './status'
import type { DeviceConsent, DeviceDetail, DeviceSummary, DeviceType, Ts } from './types'

export type InstallCodeState = 'active' | 'expired' | 'used_up' | 'revoked'

export interface InstallCode {
  id: number
  label: string
  /** The code's last 2 characters, to tell codes apart ("…M2"). */
  hint: string
  branch_id: number | null
  branch_name: string | null
  room_id: number | null
  room_name: string | null
  max_uses: number
  uses: number
  uses_left: number
  expires_at: Ts
  revoked: boolean
  state: InstallCodeState
  created_by: string
  created_at: Ts
  last_used_at: Ts | null
  /** PCs whose Orbit Setup enrollment came from this code. */
  pcs?: number
  /** Kept encrypted: "Show code" works while the code is active (false: made before codes could be shown again). */
  stored?: boolean
}

/** The answer to "make a code" and to "Show code": the code itself is only in these answers. */
export interface InstallCodeCreated extends InstallCode {
  code: string
}

/** A PC that joined with a code (GET /install-codes/{id}/pcs). */
export type JoinedState = 'waiting' | 'pending' | 'approved' | 'retired'
export interface CodePc {
  enrollment_id: number
  /** Set when you can open the device page. */
  device_id: number | null
  alias: string | null
  hostname: string
  user_name?: string | null
  /** "Branch → Room" asked for in Orbit Setup. */
  room: string | null
  enrolled_at: Ts
  state: JoinedState
}

/** Admin → Install codes settings: the public page and the install code switch. */
export interface SetupSettings {
  public_url: string | null
  /** Orbit Setup asks for an install code (on by default). */
  require_code: boolean
}

export interface InstallCodeList {
  items: InstallCode[]
  total: number
  /** The public download page (Vercel), when a super admin set it. */
  public_url: string | null
  can_edit_public_url: boolean
}

export interface InstallCodeInput {
  label: string
  valid_hours: number
  max_uses: number
  branch_id?: number | null
  room_id?: number | null
}

export interface SetupDownloadInfo {
  available: boolean
  filename: string
  version: string | null
  size_bytes: number | null
  sha256: string | null
  built_at: Ts | null
}

/** PATCH /devices/{id}: the details the dashboard edits (empty or null clears). */
export interface DeviceDetailsInput {
  alias?: string | null
  assigned_user?: string | null
  department?: string | null
  asset_tag?: string | null
  notes?: string | null
  /** null = no category. */
  category_id?: number | null
  room_id?: number
}

/** PATCH /devices/{id}/request (T6): IT changes a waiting PC's request before approving it. Only the keys sent change. */
export interface PendingRequestInput {
  alias?: string | null
  assigned_user?: string | null
  department?: string | null
  asset_tag?: string | null
  notes?: string | null
  /** The room "Approve to the requested room" uses. */
  room_id?: number
  /** null = no category. */
  category_id?: number | null
}

export const SETUP_EXE_URL = '/api/setup/Orbit-Setup.exe'

/** The longest value per field (the backend refuses longer ones). */
export const DETAIL_LIMITS = { alias: 64, assigned_user: 120, department: 80, asset_tag: 64, notes: 2000 } as const

export const setupApi = {
  codes: () => apiGet<InstallCodeList>('/install-codes'),
  createCode: (b: InstallCodeInput) => apiPost<InstallCodeCreated>('/install-codes', b),
  revokeCode: (id: number) => apiPost<InstallCode>(`/install-codes/${id}/revoke`),
  /** The code again (after "Confirm it's you"; the dialog comes up by itself, lib/api.ts). */
  revealCode: (id: number) => apiPost<InstallCodeCreated>(`/install-codes/${id}/reveal`),
  codePcs: (id: number) => apiGet<{ items: CodePc[]; total: number }>(`/install-codes/${id}/pcs`),
  settings: () => apiGet<SetupSettings>('/install-codes/settings'),
  setPublicUrl: (publicUrl: string | null) => apiPatch<SetupSettings>('/install-codes/settings', { public_url: publicUrl }),
  /** Super admins, after "Confirm it's you". */
  setRequireCode: (requireCode: boolean) => apiPatch<SetupSettings>('/install-codes/settings', { require_code: requireCode }),
  downloadInfo: () => apiGet<SetupDownloadInfo>('/setup/download-info'),
  updateDetails: (id: number, b: DeviceDetailsInput) => apiPatch<DeviceDetail>(`/devices/${id}`, b),
  /** Pending (T6): the waiting PC's request, changed by IT (same right as approving). */
  updateRequest: (id: number, b: PendingRequestInput) => apiPatch<DeviceSummary>(`/devices/${id}/request`, b),
  /** Pending: each device goes to the room it asked for in Orbit Setup (devices without one are skipped). */
  approveToRequestedRooms: (ids: number[], types?: Record<number, DeviceType>, categories?: Record<number, number | null>) =>
    apiPost<{ approved: number; skipped: { id: number; reason: string }[] }>('/devices/approve-bulk', {
      ids,
      use_naming_rule: false,
      use_requested_room: true,
      types,
      ...(categories && Object.keys(categories).length ? { categories } : {}),
    }),
}

// ---- install codes ---------------------------------------------------------------------------------------------

/** Crockford base 32, as in app/setup.py: no I, L, O or U. */
export const CODE_ALPHABET = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'

/** "k7p 4qx-m2" → "K7P-4QX-M2"; O reads as 0, I and L as 1. null = not a code. */
export function normalizeCode(raw: string | null | undefined): string | null {
  if (!raw) return null
  const v = raw
    .replace(/[\s\-_.]+/g, '')
    .toUpperCase()
    .replace(/O/g, '0')
    .replace(/[IL]/g, '1')
  if (v.length !== 8 || [...v].some((c) => !CODE_ALPHABET.includes(c))) return null
  return `${v.slice(0, 3)}-${v.slice(3, 6)}-${v.slice(6)}`
}

/** The install code in a page address's fragment (`#code=K7P-4QX-M2`); a fragment never reaches a server. */
export function codeFromHash(hash: string): string | null {
  const params = new URLSearchParams(hash.replace(/^#/, ''))
  return normalizeCode(params.get('code'))
}

/** `url` with `#code=…` (any fragment it had is replaced; a bare origin gets a "/"). */
export function withCode(url: string, code: string): string {
  const base = url.split('#')[0]
  const withPath = /^https?:\/\/[^/]+$/i.test(base) ? `${base}/` : base
  return `${withPath}#code=${encodeURIComponent(code)}`
}

/**
 * The Orbit download page for PCs on the office network. When the dashboard is open on the name "orbit", the link
 * uses the host's IP instead: a new PC has no "orbit" hosts entry before the install (lib/install-agent.ts).
 */
export function orbitGetUrl(loc: Pick<Location, 'protocol' | 'hostname' | 'port' | 'origin'>, code?: string | null): string {
  const url = linkUrl('/get', loc)
  return code ? withCode(url, code) : url
}

export const codeStateStatus: Record<InstallCodeState, StatusView> = {
  active: { kind: 'ok', label: 'Active' },
  expired: { kind: 'unknown', label: 'Expired' },
  used_up: { kind: 'unknown', label: 'Used up' },
  revoked: { kind: 'unknown', label: 'Cancelled' },
}

/** "3 of 10 PCs". */
export function usesText(c: Pick<InstallCode, 'uses' | 'max_uses'>): string {
  return `${c.uses} of ${c.max_uses} ${c.max_uses === 1 ? 'PC' : 'PCs'}`
}

/** Where a code's PCs may go: "Head Office → Sales", "Head Office (any room)", or "Any room you manage". */
export function codeWhere(c: Pick<InstallCode, 'branch_name' | 'room_name'>): string {
  if (c.room_name) return c.branch_name ? `${c.branch_name} → ${c.room_name}` : c.room_name
  if (c.branch_name) return `${c.branch_name} (any room)`
  return 'Any room you manage'
}

export const VALID_FOR: { hours: number; label: string }[] = [
  { hours: 4, label: '4 hours' },
  { hours: 8, label: '8 hours' },
  { hours: 24, label: '1 day' },
  { hours: 72, label: '3 days' },
  { hours: 168, label: '7 days' },
  { hours: 720, label: '30 days' },
]

/** When a code ends, from now: "in 45m", "in 5h", "in 3d", or "ended" once it is past. */
export function timeLeft(ts: string, now: number = Date.now()): string {
  const s = Math.round((Date.parse(ts) - now) / 1000)
  if (Number.isNaN(s) || s <= 0) return 'ended'
  if (s < 3600) return `in ${Math.max(1, Math.floor(s / 60))}m`
  if (s < 86400) return `in ${Math.floor(s / 3600)}h`
  return `in ${Math.floor(s / 86400)}d`
}

/** A plain message for a failed code request. */
export function describeError(e: unknown, fallback: string): string {
  return e instanceof Error && e.message ? e.message : fallback
}

/** "Show code": only a working code that Orbit kept (made since codes can be shown again). */
export function revealState(c: Pick<InstallCode, 'state' | 'stored'>): 'show' | 'old' | 'masked' {
  if (c.state !== 'active') return 'masked'
  return c.stored ? 'show' : 'old'
}

export const OLD_CODE_NOTE = 'Made before codes could be shown again: make a new code.'

export const joinedStateStatus: Record<JoinedState, StatusView> = {
  waiting: { kind: 'info', label: 'Installing' },
  pending: { kind: 'warn', label: 'Pending' },
  approved: { kind: 'ok', label: 'Approved' },
  retired: { kind: 'unknown', label: 'Retired' },
}

// ---- the install code switch (Admin → Install codes, super admins) ------------------------------------------------

export const REQUIRE_CODE_LABEL = 'Ask for an install code in Orbit Setup'
export const REQUIRE_CODE_OFF_NOTE =
  'Off: anyone on the office network can add a PC to Pending; nothing works on it until an admin approves it.'

/** The line under the switch, for its current state. */
export function requireCodeSummary(requireCode: boolean): string {
  return requireCode
    ? 'On: Orbit Setup asks for a working install code before it installs.'
    : "Off: Orbit Setup doesn't ask for a code. Each PC waits under Pending until an admin approves it."
}

/** The "Install agent" dialog's Orbit Setup steps: with the switch off, an install code is optional. */
export function setupSteps(requireCode: boolean | undefined): { codeOptional: boolean; code: string; run: string; button: string } {
  if (requireCode === false)
    return {
      codeOptional: true,
      code: 'Optional: make an install code to preselect the room. Orbit Setup doesn’t ask for one now.',
      run: "download Orbit Setup and run it. It asks for the PC's name, branch and room, and its user agrees once.",
      button: 'Make an install code (optional)',
    }
  return {
    codeOptional: false,
    code: 'Make an install code (it works for a set time and number of PCs).',
    run: "download Orbit Setup and type the code. It asks for the PC's name, branch and room, and its user agrees once.",
    button: 'Make an install code',
  }
}

// ---- device details ----------------------------------------------------------------------------------------------

/** How pages name a device: the alias first, the Windows name next to it ("Front desk" · "DESKTOP-7GH2K1Q"). */
export function deviceNames(d: { hostname: string; alias?: string | null }): { primary: string; secondary: string | null } {
  const alias = d.alias?.trim()
  if (alias && alias.toLowerCase() !== d.hostname.toLowerCase()) return { primary: alias, secondary: d.hostname }
  return { primary: d.hostname, secondary: null }
}

/** "Front desk (DESKTOP-7GH2K1Q)", or the Windows name alone. */
export function deviceLabel(d: { hostname: string; alias?: string | null }): string {
  const n = deviceNames(d)
  return n.secondary ? `${n.primary} (${n.secondary})` : n.primary
}

/** The starts of the backend's notes for a room a pending PC asked for (app/setup.py _note). */
export const REQUESTED_ROOM_PREFIXES = ['Requested in Orbit Setup:', 'Chosen on the PC:', 'Chosen by IT:'] as const

/**
 * A pending device's suggested room came from Orbit Setup (or the PC's "Change details", or IT on the Pending page),
 * not from an RDP-connected PC record: the backend's note (app/setup.py _note) says so. Only these rooms "Approve to
 * requested rooms" uses.
 */
export function isRequestedRoom(d: { suggested_room_id?: number | null; placement_note?: string | null }): boolean {
  const note = d.placement_note ?? ''
  return d.suggested_room_id != null && REQUESTED_ROOM_PREFIXES.some((p) => note.startsWith(p))
}

/** "Agreed by Neha Verma on 30 Sep 2026, 10:15" */
export function consentLine(c: DeviceConsent | null | undefined): string {
  if (!c) return 'No consent recorded'
  return `Agreed by ${c.by?.trim() || 'the PC’s user'} on ${absoluteTime(c.at)}`
}

/** Trimmed text; empty becomes null (the backend clears the field). */
export function cleanField(v: string): string | null {
  const t = v.trim()
  return t ? t : null
}

// ---- what IT can see: the same wording as the consent text in backend/app/setup.py ----------------------------------

export const CONSENT_SUMMARY: { title: string; items: string[] }[] = [
  {
    title: 'What IT can do on this PC',
    items: [
      'Connect to this PC to help you. You see a notice when someone connects, and a bar at the top of the screen while they are connected.',
      'Take a picture of the screen when it is needed.',
      'Restart or shut down this PC. You get a warning first, so you can save your work.',
      'Install and update software, including Windows updates.',
      'Send you messages that pop up on the screen.',
    ],
  },
  {
    title: 'What Orbit collects',
    items: [
      'The hardware and the software installed on this PC.',
      'Who signs in and out, and when.',
      'Work hours: when the PC is in use and when it is idle (from keyboard and mouse activity, not what you type).',
      'How long each app is in use.',
      'USB devices plugged in, crashes and printers.',
      'Copy-paste: when something is copied, from which app, what kind (text, files, a picture) and how big, and the names and sizes of files copied to USB drives. Not the copied text itself, unless IT turns on a short preview (the first 100 characters) for this PC.',
      'Network use: how much data this PC sends and receives.',
    ],
  },
  {
    title: 'What Orbit never does',
    items: ['It never records what you type.', 'It never reads your chats, email or files.', 'It never records your screen all day.'],
  },
]
