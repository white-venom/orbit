// Agent releases (super admin only): signed release bundles built on the host PC with New-OrbitRelease.ps1 and
// uploaded on Admin → Agent updates → Releases. Types mirror docs/api-contract.md "Agent releases"; the upload is a
// streamed application/octet-stream body with progress, like the software library's.
import { ApiError, apiGet, apiPost } from './api'
import type { StatusView } from './status'
import type { AgentInstallerLink } from './install-agent'
import type { AgentPlatform } from './agent-updates'

export type ReleaseSource = 'host' | 'uploaded'

export interface ReleaseInstaller {
  filename: string
  size_bytes: number
  sha256: string
  built_at: string
  source: ReleaseSource
  /** A release signed with a key Orbit trusts names exactly this zip, so Orbit Setup accepts it. */
  signed: boolean
}

export interface AgentRelease {
  version: string
  /** Published over SSH on the host PC, or uploaded on this page as a release bundle. */
  source: ReleaseSource
  published_at: string | null
  published_by: string | null
  built_at: string | null
  /** The Windows user on the host PC who built and signed the release. */
  built_by: string | null
  notes: string
  key_id: string | null
  demo: boolean
  /** A published version that can be rolled out. */
  update_registered: boolean
  /** Its update package files are on the Orbit server. */
  update_present: boolean
  installer: ReleaseInstaller | null
  used_for_new_installs: boolean
  devices_on: number
  rollouts: number
  /** windows | linux (older backends: missing = Windows). */
  platform?: AgentPlatform
}

export interface AgentReleasesPage {
  as_of: string
  /** The super admin's choice for new installs; null = always the newest. */
  installer_version: string | null
  /** What new installs get now. */
  installer_in_use: string | null
  /** The chosen zip is gone (new installs get the newest), or the one in use has no signed release. */
  warning: string | null
  trusted_key_ids: string[]
  max_upload_bytes: number
  releases: AgentRelease[]
}

export interface ReleaseUploadResult {
  version: string
  result: 'uploaded' | 'already_uploaded'
  message: string
  registered: boolean
  update: 'added' | 'same'
  installer: 'added' | 'same'
  key_id: string
  installer_sha256: string
  /** Request 142: new installs (and automatic updates) were kept on this version; the upload changed nothing. */
  kept_version?: string | null
  /** What new installs get now. */
  new_installs_version?: string | null
  /** Offer "Roll out to all PCs" for this upload. */
  can_roll_out?: boolean
}

/** What "Roll out to all PCs" would do (GET /agent-updates/releases/{version}/roll-out). */
export interface RollOutPreview {
  version: string
  pcs: number
  trading_pcs: number
  pilots: number
  pilot_source: 'picked' | 'lab' | 'auto' | 'none'
  automatic_on: boolean
  max_failures: number
  soak_hours: number
  new_installs_version: string | null
  ready: boolean
  why_not: string | null
}

export const rollOutPreview = (version: string) =>
  apiGet<RollOutPreview>(`/agent-updates/releases/${encodeURIComponent(version)}/roll-out`)
/** Super admins, "confirm it's you": new installs get `version` and automatic updates roll it out. */
export const rollOut = (version: string) =>
  apiPost<{ version: string; message: string }>(`/agent-updates/releases/${encodeURIComponent(version)}/roll-out`)

/** The confirm dialog's lines for "Roll out to all PCs", in plain words. */
export function rollOutLines(p: RollOutPreview): string[] {
  const lines = [`${p.pcs} ${p.pcs === 1 ? 'PC gets' : 'PCs get'} PC Helper ${p.version}.`]
  if (p.trading_pcs > 0)
    lines.push(`${p.trading_pcs} of them ${p.trading_pcs === 1 ? 'is a trading PC' : 'are trading PCs'}: they update only after the market closes.`)
  lines.push(
    p.pilots > 0
      ? `It goes to ${p.pilots} pilot ${p.pilots === 1 ? 'device' : 'devices'} first, then 25 % of the PCs, then all, ${p.soak_hours} h apart.`
      : `It goes to 25 % of the PCs first, then all, ${p.soak_hours} h apart (no pilot devices).`,
  )
  lines.push(
    `It pauses by itself when a PC refuses the package or ${p.max_failures} PCs fail on it. A failure the PC caused itself (an antivirus, a full disk, a cut-off install) doesn't count: it shows as "needs a look on the PC".`,
  )
  if (!p.automatic_on) lines.push('Automatic updates are off now: this turns them on.')
  return lines
}

export const RELEASES_QUERY_KEY = ['agent-releases']
export const MAX_RELEASE_BYTES = 300 * 1024 * 1024
export const RELEASE_HELP =
  'Build and sign the release on the host PC with New-OrbitRelease.ps1. Orbit checks the signature with the key the PCs trust; it never signs anything itself.'

export const agentReleases = () => apiGet<AgentReleasesPage>('/agent-updates/releases')
/** null = always the newest. Needs "confirm it's you" (the shared dialog asks when needed). */
export const setInstallerVersion = (version: string | null) =>
  apiPost<AgentReleasesPage>('/agent-updates/installer-version', { version })
/** A 1-hour download link bound to this installer version (super admins). */
export const releaseInstallerLink = (version: string) => apiPost<AgentInstallerLink>('/agent-installer/link', { version })
export const releaseInstallerDownloadUrl = (version: string) =>
  `/api/agent-installer/download?version=${encodeURIComponent(version)}`

/** The local checks before an upload (the server checks again, and everything else). */
export function validateReleaseFile(file: { name: string; size: number } | null, max = MAX_RELEASE_BYTES): string | null {
  if (!file) return 'Choose the release file (Orbit-Release-<version>.zip)'
  if (!/\.zip$/i.test(file.name)) return 'A release is a .zip file: Orbit-Release-<version>.zip from New-OrbitRelease.ps1'
  if (file.size === 0) return 'The file is empty'
  if (file.size > max) return `The file is too large: a release is at most ${Math.round(max / 1024 / 1024)} MB`
  return null
}

/** "Orbit-Release-0.2.4.zip" → "0.2.4" (shown before the upload; the server reads the version from release.json). */
export function versionFromFileName(name: string): string | null {
  const m = /^Orbit-Release-(\d{1,4}\.\d{1,4}\.\d{1,6})(?:\s*\(\d+\))?\.zip$/i.exec(name.trim())
  return m ? m[1] : null
}

/**
 * Uploads a release bundle with progress. "Confirm it's you" is asked first (preflight, through the shared step-up
 * dialog), so the big body is sent once. Rejects with ApiError (status 0 when the connection was lost or cancelled).
 */
export async function uploadRelease(
  file: Blob & { name: string },
  onProgress?: (loaded: number, total: number) => void,
  signal?: AbortSignal,
): Promise<ReleaseUploadResult> {
  await apiPost<{ ok: boolean; max_bytes: number }>('/agent-updates/releases/preflight', { size_bytes: file.size, filename: file.name })
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', '/api/agent-updates/releases')
    xhr.withCredentials = true
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress?.(e.loaded, e.total)
    }
    xhr.onload = () => {
      let data: { detail?: unknown; code?: string } | null
      try {
        data = xhr.responseText ? (JSON.parse(xhr.responseText) as { detail?: unknown; code?: string }) : null
      } catch {
        data = null
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data as unknown as ReleaseUploadResult)
      else {
        let msg = typeof data?.detail === 'string' ? data.detail : `Upload failed (${xhr.status})`
        if (data?.code === 'step_up_required') msg = "The confirmation ran out during the upload. Upload the file again (Orbit asks \"Confirm it's you\" first)."
        reject(new ApiError(xhr.status, msg, data?.code))
      }
    }
    xhr.onerror = () => reject(new ApiError(0, 'The upload stopped: the connection to Orbit was lost', 'upload_failed'))
    xhr.onabort = () => reject(new ApiError(0, 'Upload cancelled', 'upload_cancelled'))
    if (signal) {
      if (signal.aborted) {
        reject(new ApiError(0, 'Upload cancelled', 'upload_cancelled'))
        return
      }
      signal.addEventListener('abort', () => xhr.abort(), { once: true })
    }
    xhr.send(file)
  })
}

/** The installer column's badge: what Orbit Setup does with it. */
export function installerStatus(r: Pick<AgentRelease, 'installer'>): StatusView {
  if (!r.installer) return { kind: 'unknown', label: 'No installer zip' }
  return r.installer.signed ? { kind: 'ok', label: 'Signed' } : { kind: 'warn', label: 'Not signed' }
}

export function sourceLabel(s: ReleaseSource): string {
  return s === 'uploaded' ? 'Uploaded here' : 'Host publish'
}

/** The update package column: can it be rolled out? */
export function updateStatus(r: Pick<AgentRelease, 'update_registered' | 'update_present' | 'demo'>): StatusView {
  if (!r.update_registered) return { kind: 'unknown', label: 'No update package' }
  if (r.demo) return { kind: 'unknown', label: 'Demo, no files' }
  return r.update_present ? { kind: 'ok', label: 'Ready to roll out' } : { kind: 'warn', label: 'Files missing' }
}

/** "1a2b3c4d5e6f" (the first 12 hex characters) for tables; the full value goes in a tooltip. */
export function shortHash(sha: string, n = 12): string {
  return sha.length > n ? sha.slice(0, n) : sha
}

/** Sort key for "1.2.3" versions (numeric, not text). */
export function versionSortKey(v: string): string {
  return v
    .split('.')
    .map((n) => n.padStart(6, '0'))
    .join('.')
}
