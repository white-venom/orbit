// Software library (Phase 2, req 28): installers uploaded by super admins, installed silently on PCs as SYSTEM.
// Types mirror docs/api-contract.md "Jobs, scripts and software".
import { ApiError, apiDelete, apiGet, apiPatch, apiPost } from './api'
import type { Job } from './jobs'
import type { Ts } from './types'

export type PackageKind = 'msi' | 'exe'

export interface SoftwarePackage {
  id: number
  name: string
  version: string
  kind: PackageKind
  /** The uploaded file's name (shown only). */
  file_name: string
  size_bytes: number
  /** Computed by the server; every PC checks it before running the installer. */
  sha256: string
  install_args: string
  /** Skip PCs where an installed program's name starts with this. */
  detect_name: string | null
  notes: string
  is_active: boolean
  created_by: string
  created_at: Ts
  /** False: the file is missing from the Orbit server (installs would fail). */
  file_present: boolean
}

export interface PackageMeta {
  name: string
  version: string
  kind: PackageKind
  install_args: string
  detect_name: string
  notes: string
}

export const MAX_UPLOAD_BYTES = 2 * 1024 ** 3
export const DEFAULT_MSI_ARGS = '/qn /norestart'

export const listPackages = () => apiGet<{ items: SoftwarePackage[]; total: number }>('/software')
export const updatePackage = (id: number, b: Partial<Omit<PackageMeta, 'kind'>> & { is_active?: boolean }) =>
  apiPatch<SoftwarePackage>(`/software/${id}`, b)
export const deletePackage = (id: number) => apiDelete<void>(`/software/${id}`)
export const installPackage = (id: number, deviceIds: number[]) =>
  apiPost<Job>(`/software/${id}/install`, { device_ids: deviceIds })

/** The query string of an upload: the metadata (empty values left out) and the file's name (display only). */
export function uploadQuery(meta: PackageMeta, fileName: string): string {
  const q = new URLSearchParams()
  const add = (k: string, v: string) => {
    if (v.trim() !== '') q.set(k, v.trim())
  }
  add('name', meta.name)
  add('version', meta.version)
  q.set('kind', meta.kind)
  add('install_args', meta.install_args)
  add('detect_name', meta.detect_name)
  add('notes', meta.notes)
  add('file_name', fileName)
  return q.toString()
}

/**
 * Uploads an installer with progress. It is the one non-JSON call in Orbit: the file goes as
 * application/octet-stream with the same session cookie (same origin). No "confirm it's you" is needed, so the
 * big body is never sent twice.
 */
export function uploadPackage(
  file: Blob & { name: string },
  meta: PackageMeta,
  onProgress?: (loaded: number, total: number) => void,
  signal?: AbortSignal,
): Promise<SoftwarePackage> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `/api/software/upload?${uploadQuery(meta, file.name)}`)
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
      if (xhr.status >= 200 && xhr.status < 300) resolve(data as unknown as SoftwarePackage)
      else {
        const msg = typeof data?.detail === 'string' ? data.detail : `Upload failed (${xhr.status})`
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

/** "setup.MSI" → "msi"; anything else → null. */
export function kindFromFileName(name: string): PackageKind | null {
  const ext = name.toLowerCase().split('.').pop()
  return ext === 'msi' || ext === 'exe' ? ext : null
}

/** SI units, like the rest of Orbit: "1.9 MB", "740 KB", "2.1 GB". */
export function formatBytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—'
  const units = ['bytes', 'KB', 'MB', 'GB', 'TB']
  let v = n
  let i = 0
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000
    i++
  }
  return i === 0 ? `${v} ${units[0]}` : `${v >= 100 ? Math.round(v) : v.toFixed(1)} ${units[i]}`
}

/** Field errors for the upload dialog (the server checks the same, and the file's first bytes). */
export function validateUpload(meta: PackageMeta, file: { name: string; size: number } | null): Partial<Record<keyof PackageMeta | 'file', string>> {
  const e: Partial<Record<keyof PackageMeta | 'file', string>> = {}
  if (!file) e.file = 'Choose an installer file (.msi or .exe)'
  else if (!kindFromFileName(file.name)) e.file = 'Only .msi and .exe installers can be uploaded'
  else if (file.size === 0) e.file = 'The file is empty'
  else if (file.size > MAX_UPLOAD_BYTES) e.file = 'The file is too large: at most 2 GB'
  if (!meta.name.trim()) e.name = 'Give the software a name'
  if (!meta.version.trim()) e.version = 'Give the version'
  if (meta.kind === 'exe' && !meta.install_args.trim()) e.install_args = 'An EXE needs its silent-install arguments (for example /S)'
  return e
}

/** What the install dialog says will happen. */
export function installSummary(p: Pick<SoftwarePackage, 'kind' | 'install_args' | 'detect_name'>, devices: number): string {
  const how = p.kind === 'msi' ? `msiexec /i … ${p.install_args}` : `the installer with ${p.install_args}`
  const skip = p.detect_name ? ` · skips PCs that already have "${p.detect_name}"` : ''
  return `${devices} ${devices === 1 ? 'device' : 'devices'} · installs silently as SYSTEM (${how})${skip}`
}
