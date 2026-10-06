// Orbit's file explorer (Remote → Files): API calls, types and the small rules the Files page uses (paths,
// breadcrumbs, sorting, file types, names). The page itself is pages/device-files.tsx; the backend is
// routers/files.py (docs/api-contract.md "Files").
import { ApiError, apiDelete, apiGet, apiPost } from './api'
import type { Ts } from './types'
import type { Consent } from './remote'

export type FilesOs = 'windows' | 'linux'
export type EntryKind = 'drive' | 'folder' | 'file'

export interface FileEntry {
  name: string
  kind: EntryKind
  /** The entry's own path (open it, download it). */
  path: string
  /** Bytes; a drive's total size. */
  size: number | null
  modified: Ts | null
  /** Drives: free bytes. */
  free: number | null
  drive_type: string | null
}

export interface FilesListing {
  path: string
  /** null at the top (the drive list on Windows, / on Linux). */
  parent: string | null
  entries: FileEntry[]
  as_of: Ts
}

export interface PlaceGroup {
  user: string
  signed_in: boolean
  home: string
  folders: { label: string; path: string }[]
}

export interface FilesSession {
  session_id: string
  device_id: number
  hostname: string
  os: FilesOs
  /** "" (the drives) on Windows, "/" on Linux. */
  root: string
  consent: Consent
  opened_at: Ts
  /** MeshCentral ends the session then. */
  expires_at: Ts
  idle_minutes: number
  max_upload_bytes: number
  drives: FileEntry[]
  places: PlaceGroup[]
}

export interface DeleteResult {
  deleted: string[]
  /** Still there afterwards: open in a program, or the PC refused. */
  failed: string[]
  /** Were not in the folder any more. */
  missing: string[]
}

const base = (deviceId: number, sid: string) => `/devices/${deviceId}/files/sessions/${encodeURIComponent(sid)}`

export const filesApi = {
  /** Opens a file session ("Confirm it's you"; may wait while the person at the PC clicks Allow). */
  open: (deviceId: number) => apiPost<FilesSession>(`/devices/${deviceId}/files/sessions`, {}),
  close: (deviceId: number, sid: string) => apiDelete<void>(base(deviceId, sid)),
  list: (deviceId: number, sid: string, path: string) => apiGet<FilesListing>(`${base(deviceId, sid)}/list`, { path }),
  mkdir: (deviceId: number, sid: string, path: string, name: string) =>
    apiPost<FileEntry>(`${base(deviceId, sid)}/folders`, { path, name }),
  rename: (deviceId: number, sid: string, path: string, name: string, newName: string) =>
    apiPost<FileEntry>(`${base(deviceId, sid)}/rename`, { path, name, new_name: newName }),
  remove: (deviceId: number, sid: string, path: string, names: string[], recursive: boolean) =>
    apiPost<DeleteResult>(`${base(deviceId, sid)}/delete`, { path, names, recursive }),
}

/** The download link (same session cookie; the browser can also open it itself for very big files). */
export function downloadUrl(deviceId: number, sid: string, path: string): string {
  return `/api${base(deviceId, sid)}/download?${new URLSearchParams({ path }).toString()}`
}

/** Ends the session while the page goes away (a normal request may be cut off then). */
export function closeOnExit(deviceId: number, sid: string): void {
  try {
    void fetch(`/api${base(deviceId, sid)}`, { method: 'DELETE', keepalive: true, credentials: 'same-origin' }).catch(
      () => undefined,
    )
  } catch {
    // The page is going away: nothing to tell anyone.
  }
}

async function responseText(xhr: XMLHttpRequest): Promise<string> {
  try {
    // A download asks for a blob, so its error body is a blob too.
    return xhr.response instanceof Blob ? await xhr.response.text() : String(xhr.responseText ?? '')
  } catch {
    return ''
  }
}

function errorBody(text: string): { detail?: unknown; code?: string } | null {
  try {
    return text ? (JSON.parse(text) as { detail?: unknown; code?: string }) : null
  } catch {
    return null
  }
}

async function xhrError(xhr: XMLHttpRequest, fallback: string): Promise<ApiError> {
  const data = errorBody(await responseText(xhr))
  const msg = typeof data?.detail === 'string' ? data.detail : `${fallback} (${xhr.status})`
  return new ApiError(xhr.status, msg, data?.code)
}

/**
 * Uploads one file into `folder` with progress, as application/octet-stream (like the software library): the body
 * goes once, so no "Confirm it's you" retry; the session already holds that confirmation.
 */
export function uploadFile(
  deviceId: number,
  sid: string,
  folder: string,
  file: Blob & { name: string },
  opts: { overwrite?: boolean; onProgress?: (loaded: number, total: number) => void; signal?: AbortSignal } = {},
): Promise<FileEntry> {
  return new Promise((resolve, reject) => {
    const q = new URLSearchParams({ path: folder, name: file.name })
    if (opts.overwrite) q.set('overwrite', 'true')
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `/api${base(deviceId, sid)}/upload?${q.toString()}`)
    xhr.withCredentials = true
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) opts.onProgress?.(e.loaded, e.total)
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText) as FileEntry)
        } catch {
          reject(new ApiError(xhr.status, 'Orbit sent an answer it could not read', 'bad_answer'))
        }
      } else void xhrError(xhr, 'Upload failed').then(reject)
    }
    xhr.onerror = () => reject(new ApiError(0, 'The upload stopped: the connection to Orbit was lost', 'upload_failed'))
    xhr.onabort = () => reject(new ApiError(0, 'Upload cancelled', 'cancelled'))
    if (opts.signal) {
      if (opts.signal.aborted) {
        reject(new ApiError(0, 'Upload cancelled', 'cancelled'))
        return
      }
      opts.signal.addEventListener('abort', () => xhr.abort(), { once: true })
    }
    xhr.send(file)
  })
}

/** Downloads one file into memory with progress (the page then saves it). */
export function downloadFile(
  url: string,
  opts: { onProgress?: (loaded: number, total: number) => void; signal?: AbortSignal } = {},
): Promise<Blob> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('GET', url)
    xhr.withCredentials = true
    xhr.responseType = 'blob'
    xhr.onprogress = (e) => opts.onProgress?.(e.loaded, e.lengthComputable ? e.total : 0)
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve(xhr.response as Blob)
      else void xhrError(xhr, 'Download failed').then(reject)
    }
    xhr.onerror = () => reject(new ApiError(0, 'The download stopped: the connection to Orbit was lost', 'download_failed'))
    xhr.onabort = () => reject(new ApiError(0, 'Download cancelled', 'cancelled'))
    if (opts.signal) {
      if (opts.signal.aborted) {
        reject(new ApiError(0, 'Download cancelled', 'cancelled'))
        return
      }
      opts.signal.addEventListener('abort', () => xhr.abort(), { once: true })
    }
    xhr.send()
  })
}

/** Files bigger than this go to the browser's own download (shown in its download bar), not through memory. */
export const BROWSER_DOWNLOAD_BYTES = 1_000_000_000

/** Saves a downloaded file with its name (an object URL the browser saves). */
export function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 60_000)
}

// ---- paths ----------------------------------------------------------------------------------------------------

export interface Crumb {
  label: string
  path: string
}

/** The address bar's pieces: "This PC › C: › Users › x" (Windows), "/ › home › x" (Linux). */
export function breadcrumbs(os: FilesOs, path: string): Crumb[] {
  if (os === 'linux') {
    const parts = path.split('/').filter(Boolean)
    return [{ label: '/', path: '/' }, ...parts.map((p, i) => ({ label: p, path: '/' + parts.slice(0, i + 1).join('/') }))]
  }
  const crumbs: Crumb[] = [{ label: 'This PC', path: '' }]
  if (!path) return crumbs
  const parts = path.split('\\').filter(Boolean)
  parts.forEach((p, i) => {
    const joined = parts.slice(0, i + 1).join('\\')
    crumbs.push({ label: p, path: i === 0 ? `${joined}\\` : joined })
  })
  return crumbs
}

/** The breadcrumbs to show in `max` places: the first, "…", then the last ones (phones). */
export function collapseCrumbs(crumbs: Crumb[], max: number): (Crumb | null)[] {
  if (crumbs.length <= max || max < 3) return crumbs
  return [crumbs[0], null, ...crumbs.slice(crumbs.length - (max - 2))]
}

/** The folder above, or null at the top. */
export function parentPath(os: FilesOs, path: string): string | null {
  if (os === 'linux') {
    if (path === '/' || path === '') return null
    const cut = path.replace(/\/+$/, '').lastIndexOf('/')
    return cut <= 0 ? '/' : path.slice(0, cut)
  }
  if (path === '') return null
  if (/^[A-Z]:\\$/i.test(path)) return ''
  const cut = path.replace(/\\+$/, '').lastIndexOf('\\')
  const head = path.slice(0, cut)
  return /^[A-Z]:$/i.test(head) ? `${head}\\` : head
}

export function joinPath(os: FilesOs, folder: string, name: string): string {
  if (os === 'linux') return `${folder === '/' ? '' : folder.replace(/\/+$/, '')}/${name}`
  if (folder === '') return `${name.replace(/[\\/]+$/, '')}\\`
  return `${folder.replace(/\\+$/, '')}\\${name}`
}

/** A path the user typed or pasted ("Copy as path" adds quotes), tidied; the server checks it fully. */
export function tidyTypedPath(os: FilesOs, typed: string): string {
  let s = typed.trim().replace(/^"(.*)"$/, '$1').trim()
  if (os === 'linux') {
    if (!s) return '/'
    s = s.replace(/\/{2,}/g, '/')
    return s.length > 1 ? s.replace(/\/+$/, '') : s
  }
  if (s === '' || s === '\\' || s.toLowerCase() === 'this pc') return ''
  s = s.replace(/\//g, '\\').replace(/\\{2,}/g, '\\')
  const drive = /^([a-z]):(.*)$/i.exec(s)
  if (!drive) return s
  const rest = drive[2].replace(/^\\+/, '').replace(/\\+$/, '')
  return `${drive[1].toUpperCase()}:\\${rest}`
}

export function sameName(os: FilesOs, a: string, b: string): boolean {
  return os === 'linux' ? a === b : a.toLowerCase() === b.toLowerCase()
}

const WINDOWS_BAD = /[<>:"/\\|?*]/
const WINDOWS_RESERVED = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$/i

/** Why this new name can't be used, or null (the same rules as the server's). */
export function nameProblem(os: FilesOs, raw: string): string | null {
  const name = raw.trim()
  if (!name) return 'Type a name'
  if (name.length > 255) return 'This name is too long (at most 255 characters)'
  if (name === '.' || name === '..') return `"${name}" can't be used as a name`
  // eslint-disable-next-line no-control-regex
  if (/[\x00-\x1f\x7f]/.test(name)) return 'This name has characters a name can’t have'
  if (os === 'linux') return name.includes('/') ? 'A name can’t contain /' : null
  const bad = [...new Set(name.split('').filter((ch) => WINDOWS_BAD.test(ch)))]
  if (bad.length) return `A name can’t contain ${bad.join(' ')}`
  if (/[. ]$/.test(name)) return 'A name can’t end with a dot or a space'
  if (WINDOWS_RESERVED.test(name)) return `Windows keeps "${name}" for itself: pick another name`
  return null
}

/** Files to upload that clash with what is in the folder: `replace` = files that would be replaced, `blocked` = a
 *  folder of that name is there. */
export function uploadClashes(os: FilesOs, names: string[], entries: FileEntry[]): { replace: string[]; blocked: string[] } {
  const replace: string[] = []
  const blocked: string[] = []
  for (const n of names) {
    const hit = entries.find((e) => sameName(os, e.name, n))
    if (!hit) continue
    if (hit.kind === 'file') replace.push(n)
    else blocked.push(n)
  }
  return { replace, blocked }
}

// ---- sorting -----------------------------------------------------------------------------------------------------

export type SortKey = 'name' | 'modified' | 'type' | 'size'
export interface SortState {
  key: SortKey
  dir: 'asc' | 'desc'
}

const collator = new Intl.Collator('en', { numeric: true, sensitivity: 'base' })
const RANK: Record<EntryKind, number> = { drive: 0, folder: 1, file: 2 }

/** Drives and folders stay first (like Windows Explorer); then the chosen column, names breaking ties. */
export function sortEntries(entries: FileEntry[], sort: SortState): FileEntry[] {
  const sign = sort.dir === 'asc' ? 1 : -1
  const value = (e: FileEntry): number | string => {
    switch (sort.key) {
      case 'modified':
        return e.modified ? Date.parse(e.modified) : 0
      case 'size':
        return e.kind === 'drive' ? (e.free ?? 0) : (e.size ?? 0)
      case 'type':
        return fileTypeLabel(e)
      default:
        return e.name
    }
  }
  return [...entries].sort((a, b) => {
    if (RANK[a.kind] !== RANK[b.kind]) return RANK[a.kind] - RANK[b.kind]
    const va = value(a)
    const vb = value(b)
    const c = typeof va === 'number' && typeof vb === 'number' ? va - vb : collator.compare(String(va), String(vb))
    return c !== 0 ? c * sign : collator.compare(a.name, b.name)
  })
}

// ---- file types ---------------------------------------------------------------------------------------------------

export type IconKey =
  | 'drive'
  | 'usb'
  | 'network'
  | 'disc'
  | 'folder'
  | 'text'
  | 'sheet'
  | 'image'
  | 'archive'
  | 'video'
  | 'audio'
  | 'code'
  | 'slides'
  | 'app'
  | 'file'

const EXT_ICON: Record<string, IconKey> = {}
const EXT_LABEL: Record<string, string> = {}
function kind(icon: IconKey, label: string | null, exts: string[]) {
  for (const x of exts) {
    EXT_ICON[x] = icon
    if (label) EXT_LABEL[x] = label
  }
}
kind('text', 'Text document', ['txt'])
kind('text', 'Log file', ['log'])
kind('text', 'PDF document', ['pdf'])
kind('text', 'Word document', ['doc', 'docx', 'rtf', 'odt'])
kind('sheet', 'Excel workbook', ['xls', 'xlsx', 'xlsm', 'xlsb', 'ods'])
kind('sheet', 'CSV file', ['csv'])
kind('slides', 'PowerPoint presentation', ['ppt', 'pptx', 'odp'])
kind('image', null, ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'svg', 'ico', 'tif', 'tiff', 'heic'])
kind('archive', 'Compressed (zip) folder', ['zip'])
kind('archive', null, ['rar', '7z', 'gz', 'tgz', 'tar', 'bz2', 'xz', 'cab', 'iso'])
kind('video', null, ['mp4', 'avi', 'mkv', 'mov', 'wmv', 'webm', 'm4v'])
kind('audio', null, ['mp3', 'wav', 'm4a', 'flac', 'aac', 'ogg', 'wma'])
kind('code', null, ['js', 'ts', 'py', 'json', 'xml', 'html', 'htm', 'css', 'sql', 'yaml', 'yml', 'md', 'sh'])
kind('code', 'Configuration settings', ['ini', 'cfg', 'conf', 'config'])
kind('code', 'Windows batch file', ['bat', 'cmd'])
kind('code', 'PowerShell script', ['ps1', 'psm1'])
kind('app', 'Application', ['exe'])
kind('app', 'Windows installer', ['msi', 'msix'])
kind('app', 'Application extension', ['dll', 'sys'])
kind('file', 'Shortcut', ['lnk', 'url'])

export function extension(name: string): string {
  const dot = name.lastIndexOf('.')
  return dot > 0 && dot < name.length - 1 ? name.slice(dot + 1).toLowerCase() : ''
}

export function fileIcon(e: Pick<FileEntry, 'kind' | 'name' | 'drive_type'>): IconKey {
  if (e.kind === 'folder') return 'folder'
  if (e.kind === 'drive') {
    const t = (e.drive_type ?? '').toUpperCase()
    if (t.includes('REMOV')) return 'usb'
    if (t.includes('NET') || t.includes('REMOTE')) return 'network'
    if (t.includes('CD') || t.includes('ROM')) return 'disc'
    return 'drive'
  }
  return EXT_ICON[extension(e.name)] ?? 'file'
}

/** The Type column: "File folder", "Local disk", "Excel workbook", "PNG image", "LOG file"… */
export function fileTypeLabel(e: Pick<FileEntry, 'kind' | 'name' | 'drive_type'>): string {
  if (e.kind === 'folder') return 'File folder'
  if (e.kind === 'drive') {
    return { drive: 'Local disk', usb: 'USB drive', network: 'Network drive', disc: 'CD/DVD drive' }[fileIcon(e) as 'drive'] ?? 'Drive'
  }
  const ext = extension(e.name)
  if (!ext) return 'File'
  if (EXT_LABEL[ext]) return EXT_LABEL[ext]
  const icon = EXT_ICON[ext]
  const up = ext.toUpperCase()
  if (icon === 'image') return `${up} image`
  if (icon === 'video') return `${up} video`
  if (icon === 'audio') return `${up} audio`
  if (icon === 'archive') return `${up} archive`
  return `${up} file`
}

/** "512 B", "4.2 KB", "13 MB", "1.6 GB" (SI units, like the rest of Orbit). */
export function formatSize(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return '—'
  if (bytes < 1000) return `${bytes} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let v = bytes / 1000
  let i = 0
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000
    i++
  }
  return `${v >= 100 ? Math.round(v) : v.toFixed(1)} ${units[i]}`
}

/** The drive's line in the side pane and the Size column: "120 GB free of 256 GB". */
export function driveSpace(e: Pick<FileEntry, 'size' | 'free'>): string | null {
  if (e.free === null || e.free === undefined) return null
  return e.size ? `${formatSize(e.free)} free of ${formatSize(e.size)}` : `${formatSize(e.free)} free`
}

/** "3 items", "1 item"; with a selection "2 of 14 selected (4.1 MB)". */
export function selectionSummary(entries: FileEntry[], selected: Set<string>): string {
  const n = entries.length
  const items = `${n} ${n === 1 ? 'item' : 'items'}`
  if (selected.size === 0) return items
  const picked = entries.filter((e) => selected.has(e.name))
  const bytes = picked.filter((e) => e.kind === 'file').reduce((t, e) => t + (e.size ?? 0), 0)
  return `${items}, ${picked.length} selected${bytes > 0 ? ` (${formatSize(bytes)})` : ''}`
}

// ---- transfers ---------------------------------------------------------------------------------------------------

export type TransferState = 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'browser'

export interface Transfer {
  id: number
  kind: 'upload' | 'download'
  name: string
  /** The folder it goes into (upload) or comes from (download). */
  folder: string
  /** Download: the file's path. */
  path: string
  total: number
  loaded: number
  state: TransferState
  error?: string
  file?: File
  overwrite?: boolean
}

export type NewTransfer = Omit<Transfer, 'id' | 'loaded' | 'state' | 'error'>

/** Does one transfer; resolves with how it ended ("browser": handed to the browser's own download). */
export type TransferRunner = (
  t: Transfer,
  signal: AbortSignal,
  progress: (loaded: number, total?: number) => void,
) => Promise<'done' | 'browser'>

/**
 * The transfers panel's list: one transfer at a time (the PC's agent runs one upload or download per session), in
 * the order they were asked for. A small external store for useSyncExternalStore.
 */
export class TransferQueue {
  private items: Transfer[] = []
  private listeners = new Set<() => void>()
  private settled = new Set<(t: Transfer, error: unknown) => void>()
  private running: number | null = null
  private aborts = new Map<number, AbortController>()
  private seq = 0
  private stopped: string | null = null

  constructor(private readonly runner: TransferRunner) {}

  subscribe = (fn: () => void) => {
    this.listeners.add(fn)
    return () => {
      this.listeners.delete(fn)
    }
  }

  snapshot = (): Transfer[] => this.items

  /** Called after each transfer ends: `error` null when it worked (or went to the browser). */
  onSettled(fn: (t: Transfer, error: unknown) => void): () => void {
    this.settled.add(fn)
    return () => {
      this.settled.delete(fn)
    }
  }

  add(list: NewTransfer[]): void {
    if (list.length === 0) return
    const why = this.stopped
    this.items = [
      ...this.items,
      ...list.map<Transfer>((t) => ({
        ...t,
        id: ++this.seq,
        loaded: 0,
        state: why ? 'failed' : 'queued',
        error: why ?? undefined,
      })),
    ]
    this.emit()
    this.pump()
  }

  cancel(id: number): void {
    const t = this.items.find((x) => x.id === id)
    if (!t) return
    if (t.state === 'queued') this.update(id, { state: 'cancelled' })
    else if (t.state === 'running') this.aborts.get(id)?.abort()
  }

  clearFinished(): void {
    this.items = this.items.filter((t) => t.state === 'queued' || t.state === 'running')
    this.emit()
  }

  /** The session ended: what waits fails with `reason`, nothing new starts. */
  stop(reason: string): void {
    this.stopped = reason
    if (this.items.some((t) => t.state === 'queued')) {
      this.items = this.items.map((t) => (t.state === 'queued' ? { ...t, state: 'failed', error: reason } : t))
      this.emit()
    }
  }

  /** The page went away: what runs is cancelled and nothing new starts (until `revive`, when React mounts the same
   *  page again, as its development mode does once). */
  dispose(): void {
    this.stopped = 'closed'
    for (const c of this.aborts.values()) c.abort()
  }

  revive(): void {
    if (this.stopped === 'closed') {
      this.stopped = null
      this.pump()
    }
  }

  private update(id: number, patch: Partial<Transfer>): void {
    this.items = this.items.map((t) => (t.id === id ? { ...t, ...patch } : t))
    this.emit()
  }

  private emit(): void {
    for (const fn of this.listeners) fn()
  }

  private pump(): void {
    if (this.running !== null || this.stopped) return
    const next = this.items.find((t) => t.state === 'queued')
    if (!next) return
    this.running = next.id
    const ctrl = new AbortController()
    this.aborts.set(next.id, ctrl)
    this.update(next.id, { state: 'running', loaded: 0 })
    const progress = (loaded: number, total?: number) =>
      this.update(next.id, total ? { loaded, total } : { loaded })
    const settle = (error: unknown) => {
      const t = this.items.find((x) => x.id === next.id) ?? next
      for (const fn of this.settled) fn(t, error)
    }
    this.runner(next, ctrl.signal, progress)
      .then((how) => {
        const cur = this.items.find((t) => t.id === next.id)
        this.update(next.id, { state: how, loaded: how === 'done' ? (cur?.total ?? 0) : (cur?.loaded ?? 0) })
        settle(null)
      })
      .catch((e: unknown) => {
        if (e instanceof ApiError && e.code === 'cancelled') this.update(next.id, { state: 'cancelled' })
        else this.update(next.id, { state: 'failed', error: filesErrorText(e, 'The transfer failed') })
        settle(e)
      })
      .finally(() => {
        this.aborts.delete(next.id)
        this.running = null
        this.pump()
      })
  }
}

/** A short, plain message for a failed files call (the server's own text when it has one). */
export function filesErrorText(e: unknown, fallback = 'Something went wrong'): string {
  return e instanceof Error && e.message ? e.message : fallback
}
