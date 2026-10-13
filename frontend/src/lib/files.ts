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
  /** Files and bytes in one .zip or one folder upload. */
  max_folder_files: number
  max_folder_bytes: number
  drives: FileEntry[]
  places: PlaceGroup[]
}

/** "Download as .zip": the server counts the pick first, then streams the .zip while it reads the files. */
export interface ZipJob {
  zip_id: string
  /** The .zip's file name ("Reports.zip"). */
  name: string
  state: 'ready' | 'running' | 'done' | 'failed' | 'cancelled'
  files: number
  folders: number
  bytes: number
  files_done: number
  bytes_done: number
  /** Files and folders left out (listed in _skipped.txt inside the .zip). */
  skipped: number
  error: string | null
  /** Until the file session ends. */
  seconds_left: number
}

/** The session's tunnel: one transfer at a time (`busy`), and the time left. */
export interface FilesStatus {
  busy: boolean
  seconds_left: number
}

/** What a folder upload meets on the PC. Paths are relative, with "/" ("Reports/2026/q2.pdf"). */
export interface FolderCheck {
  files: number
  bytes: number
  new_folders: number
  /** Files already there. */
  existing: string[]
  /** A file where a folder goes, or the other way round. */
  blocked: string[]
  seconds_left: number
}

export interface FolderUploadStart {
  /** The batch: every file of the folder goes to /upload with it. */
  upload_id: string
  files: number
  folders_created: number
  /** Files to leave out (already there, "Skip existing"). */
  skip: string[]
  seconds_left: number
}

export interface FolderSummary {
  files: number
  uploaded: number
  skipped: number
  failed: number
  bytes: number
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
  status: (deviceId: number, sid: string) => apiGet<FilesStatus>(`${base(deviceId, sid)}/status`),
  /** Counts a pick for "Download as .zip" (413 over the limits); the .zip itself comes from zipUrl. */
  zip: (deviceId: number, sid: string, path: string, names: string[]) =>
    apiPost<ZipJob>(`${base(deviceId, sid)}/zips`, { path, names }),
  zipProgress: (deviceId: number, sid: string, zipId: string) =>
    apiGet<ZipJob>(`${base(deviceId, sid)}/zips/${encodeURIComponent(zipId)}`),
  zipCancel: (deviceId: number, sid: string, zipId: string) =>
    apiDelete<void>(`${base(deviceId, sid)}/zips/${encodeURIComponent(zipId)}`),
  folderCheck: (deviceId: number, sid: string, path: string, tree: UploadTree) =>
    apiPost<FolderCheck>(`${base(deviceId, sid)}/folder-uploads/check`, { path, ...treeBody(tree) }),
  folderStart: (deviceId: number, sid: string, path: string, tree: UploadTree, mode: ConflictChoice) =>
    apiPost<FolderUploadStart>(`${base(deviceId, sid)}/folder-uploads`, { path, ...treeBody(tree), mode }),
  folderFinish: (deviceId: number, sid: string, uploadId: string, cancelled: boolean) =>
    apiPost<FolderSummary>(`${base(deviceId, sid)}/folder-uploads/${encodeURIComponent(uploadId)}/finish`, { cancelled }),
}

/** The download link (same session cookie; the browser can also open it itself for very big files). */
export function downloadUrl(deviceId: number, sid: string, path: string): string {
  return `/api${base(deviceId, sid)}/download?${new URLSearchParams({ path }).toString()}`
}

/** The .zip of a counted pick (once). */
export function zipUrl(deviceId: number, sid: string, zipId: string): string {
  return `/api${base(deviceId, sid)}/zips/${encodeURIComponent(zipId)}/download`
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
  opts: {
    overwrite?: boolean
    /** The name on the PC (default: the file's own name). */
    name?: string
    /** A file of a folder upload: its batch decides about replacing. */
    batch?: string
    onProgress?: (loaded: number, total: number) => void
    signal?: AbortSignal
  } = {},
): Promise<FileEntry> {
  return new Promise((resolve, reject) => {
    const q = new URLSearchParams({ path: folder, name: opts.name ?? file.name })
    if (opts.overwrite) q.set('overwrite', 'true')
    if (opts.batch) q.set('batch', opts.batch)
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
export type TransferKind = 'upload' | 'download' | 'upload-folder' | 'download-zip'

export interface Transfer {
  id: number
  kind: TransferKind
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
  /** Folder transfers: how many files, how many are done, the one going now and how far it is (%). */
  files?: number
  filesDone?: number
  current?: string
  currentPct?: number
  /** One line about it: what it does first ("Counting the files…"), or how it ended ("2 left out"). */
  note?: string
  /** A warning that stays on the row (the file session may end before a big folder is done). */
  warning?: string
  /** Download as .zip: the names picked in `folder`. */
  names?: string[]
  /** Upload folder: the tree, and the choice about files already on the PC. */
  tree?: UploadTree
  choice?: ConflictChoice
}

export type NewTransfer = Omit<Transfer, 'id' | 'loaded' | 'state' | 'error'>

/** A transfer's progress: bytes so far, the total when it is known, and folder details. */
export type TransferProgress = (loaded: number, total?: number, detail?: Partial<Transfer>) => void

/** Does one transfer; resolves with how it ended ("browser": handed to the browser's own download). */
export type TransferRunner = (t: Transfer, signal: AbortSignal, progress: TransferProgress) => Promise<'done' | 'browser'>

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
    const progress: TransferProgress = (loaded, total, detail) =>
      this.update(next.id, { ...(total ? { loaded, total } : { loaded }), ...detail })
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

// ---- folders: upload a folder, download as .zip ---------------------------------------------------------------

/** One file of a folder upload: its path inside what was picked or dropped ("Reports/2026/q2.pdf"). */
export interface TreeFile {
  path: string
  file: File
}

export interface UploadTree {
  /** The top names: the picked folder, or what was dropped. */
  roots: string[]
  /** Every folder, parents first, "/" between names (empty ones too). */
  folders: string[]
  /** Sorted by path. */
  files: TreeFile[]
  bytes: number
  /** More files than were collected (reading stopped at the limit). */
  more?: boolean
}

export type ConflictChoice = 'replace' | 'skip'

const cleanRel = (p: string) => p.replace(/\\/g, '/').split('/').filter(Boolean).join('/')
const depth = (p: string) => p.split('/').length

/** The tree of a folder upload from file paths (and folders with nothing in them). */
export function buildUploadTree(files: TreeFile[], emptyFolders: string[] = [], more = false): UploadTree {
  const roots: string[] = []
  const folders = new Set<string>()
  const add = (parts: string[], upTo: number) => {
    if (!roots.includes(parts[0])) roots.push(parts[0])
    for (let i = 1; i <= upTo; i++) folders.add(parts.slice(0, i).join('/'))
  }
  const out: TreeFile[] = []
  for (const f of files) {
    const path = cleanRel(f.path)
    if (!path) continue
    const parts = path.split('/')
    add(parts, parts.length - 1)
    out.push({ path, file: f.file })
  }
  for (const d of emptyFolders) {
    const path = cleanRel(d)
    if (path) add(path.split('/'), path.split('/').length)
  }
  out.sort((a, b) => collator.compare(a.path, b.path))
  return {
    roots,
    folders: [...folders].sort((a, b) => depth(a) - depth(b) || collator.compare(a, b)),
    files: out,
    bytes: out.reduce((t, f) => t + f.file.size, 0),
    more,
  }
}

/** A folder picked with <input webkitdirectory>: each file knows its path in `webkitRelativePath`. */
export function treeFromDirectoryPick(files: File[]): UploadTree {
  return buildUploadTree(files.map((file) => ({ path: file.webkitRelativePath || file.name, file })))
}

/** The part of the browser's FileSystemEntry API a drop uses (a small shape, so tests can fake it). */
export interface DropEntry {
  isFile: boolean
  isDirectory: boolean
  name: string
  file?: (ok: (f: File) => void, fail?: (e: unknown) => void) => void
  createReader?: () => { readEntries: (ok: (entries: DropEntry[]) => void, fail?: (e: unknown) => void) => void }
}

/** The dropped items as entries. Call it during the drop event: the browser empties the list afterwards. */
export function dropEntries(items: ArrayLike<DataTransferItem> | null | undefined): DropEntry[] {
  const out: DropEntry[] = []
  for (const it of Array.from(items ?? [])) {
    if (it.kind !== 'file') continue
    const entry = (it as DataTransferItem & { webkitGetAsEntry?: () => DropEntry | null }).webkitGetAsEntry?.()
    if (entry) out.push(entry)
  }
  return out
}

async function readAll(dir: DropEntry): Promise<DropEntry[]> {
  const reader = dir.createReader?.()
  if (!reader) return []
  const all: DropEntry[] = []
  // readEntries gives a batch at a time (Chrome: 100) until it gives an empty one.
  for (;;) {
    const batch = await new Promise<DropEntry[]>((ok, fail) => reader.readEntries(ok, fail))
    if (!batch.length) return all
    all.push(...batch)
  }
}

/** The tree of dropped folders and files; reading stops after `maxFiles` + 1 files (the tree says `more`). */
export async function treeFromDrop(entries: DropEntry[], maxFiles = Number.POSITIVE_INFINITY): Promise<UploadTree> {
  const files: TreeFile[] = []
  const empty: string[] = []
  let more = false
  const walk = async (e: DropEntry, prefix: string): Promise<void> => {
    if (more) return
    const path = prefix ? `${prefix}/${e.name}` : e.name
    if (e.isFile && e.file) {
      const file = await new Promise<File>((ok, fail) => e.file!(ok, fail))
      if (files.length >= maxFiles) {
        more = true
        return
      }
      files.push({ path, file })
    } else if (e.isDirectory) {
      const children = await readAll(e)
      if (!children.length) empty.push(path)
      for (const c of children) await walk(c, path)
    }
  }
  for (const e of entries) await walk(e, '')
  return buildUploadTree(files, empty, more)
}

const count = (n: number) => n.toLocaleString('en-US')
/** "2 GB" for the limit (2 GiB), like the server says it. */
export const limitSize = (n: number) => (n % 1024 ** 3 === 0 ? `${n / 1024 ** 3} GB` : formatSize(n))
const ONE_AT_A_TIME = 'pick fewer folders, or do the folders one at a time.'

/** Why this folder can't be uploaded (the server checks the same), or null. */
export function folderUploadProblem(
  os: FilesOs,
  tree: UploadTree,
  limits: { maxFiles: number; maxBytes: number; maxFileBytes: number },
): string | null {
  if (!tree.files.length && !tree.folders.length) return 'Nothing to upload: the folder is empty'
  if (tree.more || tree.files.length > limits.maxFiles) {
    const n = tree.more ? `more than ${count(limits.maxFiles)}` : count(tree.files.length)
    return `This has ${n} files. At most ${count(limits.maxFiles)} files can be uploaded at once: ${ONE_AT_A_TIME}`
  }
  if (tree.bytes > limits.maxBytes)
    return `This is ${formatSize(tree.bytes)}. At most ${limitSize(limits.maxBytes)} can be uploaded at once: ${ONE_AT_A_TIME}`
  const big = tree.files.find((f) => f.file.size > limits.maxFileBytes)
  if (big) return `“${big.path}” is too big: files up to ${limitSize(limits.maxFileBytes)} can be uploaded`
  const bad = new Set<string>()
  for (const p of [...tree.folders, ...tree.files.map((f) => f.path)])
    for (const part of p.split('/')) if (nameProblem(os, part)) bad.add(part)
  if (bad.size) {
    const shown = [...bad].slice(0, 5).join(', ')
    return `These names can’t be used on the PC: ${shown}${bad.size > 5 ? ` and ${bad.size - 5} more` : ''}. Rename them and try again.`
  }
  return null
}

function treeBody(tree: UploadTree) {
  return { folders: tree.folders, files: tree.files.map((f) => ({ path: f.path, size: f.file.size })) }
}

export interface PlannedUpload {
  /** Its path in the tree. */
  path: string
  /** The folder on the PC it goes into, and its name there. */
  folder: string
  name: string
  file: File
}

/**
 * The person's answer when files of the folder are already on the PC: "replace" sends them all, "skip" leaves those
 * out, "cancel" uploads nothing (null).
 */
export function conflictPlan(
  os: FilesOs,
  base: string,
  tree: UploadTree,
  existing: string[],
  choice: ConflictChoice | 'cancel',
): { send: PlannedUpload[]; skipped: number } | null {
  if (choice === 'cancel') return null
  const key = (p: string) => (os === 'windows' ? p.toLowerCase() : p)
  const there = new Set(choice === 'skip' ? existing.map(key) : [])
  const send: PlannedUpload[] = []
  for (const f of tree.files) {
    if (there.has(key(f.path))) continue
    const parts = f.path.split('/')
    const name = parts.pop()!
    send.push({ path: f.path, folder: parts.reduce((dir, p) => joinPath(os, dir, p), base), name, file: f.file })
  }
  return { send, skipped: tree.files.length - send.length }
}

const cancelledError = (what: string) => new ApiError(0, `${what} cancelled`, 'cancelled')
const isCancelled = (e: unknown) => e instanceof ApiError && e.code === 'cancelled'
const isSessionEnded = (e: unknown) => e instanceof ApiError && e.status === 410
export const isBusy = (e: unknown) => e instanceof ApiError && e.code === 'transfer_busy'

function wait(ms: number, signal: AbortSignal, what = 'Transfer'): Promise<void> {
  return new Promise((ok, fail) => {
    if (signal.aborted) return fail(cancelledError(what))
    const onAbort = () => {
      clearTimeout(timer)
      fail(cancelledError(what))
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      ok()
    }, ms)
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

// ---- one transfer at a time per tunnel ----------------------------------------------------------------------------

/** How long a transfer waits for another one on the same PC (another tab, or a big file the browser saves). */
export const BUSY_WAIT_MS = 15 * 60_000
const BUSY_STEPS_MS = [1_000, 2_000, 3_000, 5_000, 10_000]
export const WAITING_NOTE = 'Waiting for the other transfer with this PC to finish…'
const busyTooLong = () =>
  new ApiError(409, 'Another file transfer with this PC kept it busy for 15 minutes: try again later', 'transfer_busy')

/**
 * Runs `fn`, and while the PC's tunnel is busy with another transfer (409 transfer_busy: nothing was written or
 * read) waits and runs it again, up to BUSY_WAIT_MS. `onWait(true)` while it waits. Cancel stops the wait.
 */
export async function retryWhileBusy<T>(
  fn: () => Promise<T>,
  signal: AbortSignal,
  onWait?: (waiting: boolean) => void,
  opts: { maxMs?: number; stepsMs?: number[] } = {},
): Promise<T> {
  const maxMs = opts.maxMs ?? BUSY_WAIT_MS
  const steps = opts.stepsMs ?? BUSY_STEPS_MS
  const since = Date.now()
  for (let i = 0; ; i++) {
    try {
      const out = await fn()
      if (i) onWait?.(false)
      return out
    } catch (e) {
      if (!isBusy(e)) throw e
      if (Date.now() - since >= maxMs) throw busyTooLong()
      onWait?.(true)
      await wait(steps[Math.min(i, steps.length - 1)], signal)
    }
  }
}

/** Waits until no transfer uses the PC's tunnel (the session's status), up to BUSY_WAIT_MS. */
export async function waitUntilFree(
  status: () => Promise<FilesStatus>,
  signal: AbortSignal,
  onWait?: (waiting: boolean) => void,
  opts: { maxMs?: number; stepMs?: number } = {},
): Promise<FilesStatus> {
  const since = Date.now()
  for (let waited = false; ; waited = true) {
    const s = await status()
    if (!s.busy) {
      if (waited) onWait?.(false)
      return s
    }
    if (Date.now() - since >= (opts.maxMs ?? BUSY_WAIT_MS)) throw busyTooLong()
    onWait?.(true)
    await wait(opts.stepMs ?? 2_000, signal)
  }
}

/**
 * After a big file was handed to the browser's own download: keeps the transfers panel's slot until the server
 * has sent it all (the tunnel is busy while it does), so the next transfer doesn't find the PC busy. Stops waiting
 * (without an error) on cancel; the browser keeps its download.
 */
export async function followBrowserDownload(
  status: () => Promise<FilesStatus>,
  signal: AbortSignal,
  opts: { startMs?: number; stepMs?: number } = {},
): Promise<void> {
  const step = opts.stepMs ?? 1_500
  const startBy = Date.now() + (opts.startMs ?? 15_000)
  let seen = false
  try {
    for (;;) {
      await wait(step, signal, 'Download')
      const busy = (await status()).busy
      if (busy) seen = true
      else if (seen || Date.now() > startBy) return
    }
  } catch (e) {
    if (isCancelled(e)) return
    throw e
  }
}

// ---- the file session's time left ---------------------------------------------------------------------------------

/** A careful guess of what the PC's tunnel moves per second, for the session-time warning. */
export const ASSUMED_BYTES_PER_SECOND = 1_000_000

/** A warning when `bytes` may need longer than the file session has left (null: it should fit). */
export function timeWarning(bytes: number, secondsLeft: number): string | null {
  if (bytes / ASSUMED_BYTES_PER_SECOND <= secondsLeft) return null
  const min = Math.max(1, Math.floor(secondsLeft / 60))
  return (
    `Only about ${min} min left in this file session, and this may need longer. ` +
    'To be safe, cancel, end the session, reconnect and start again.'
  )
}

// ---- upload a folder, download as .zip --------------------------------------------------------------------------

/** A folder upload stops after this many files in a row failed (the PC refuses everything, or is gone). */
export const MAX_FAILS_IN_A_ROW = 10

/**
 * Uploads a folder: the server makes its folders and starts the batch, then the files go one at a time (each with
 * its own progress), then the server writes the one audit entry. A busy tunnel (another transfer) makes it wait,
 * never fail. A file that fails is named at the end; MAX_FAILS_IN_A_ROW failures in a row, cancel or a session that
 * ended stop it.
 */
export async function runFolderUpload(
  deviceId: number,
  sid: string,
  os: FilesOs,
  t: Transfer,
  signal: AbortSignal,
  progress: TransferProgress,
  api: {
    start: typeof filesApi.folderStart
    finish: typeof filesApi.folderFinish
    upload: typeof uploadFile
    status: typeof filesApi.status
    busySteps?: number[]
  } = {
    start: filesApi.folderStart,
    finish: filesApi.folderFinish,
    upload: uploadFile,
    status: filesApi.status,
  },
): Promise<'done'> {
  const tree = t.tree
  if (!tree) throw new ApiError(0, 'Nothing to upload', 'bad_transfer')
  const choice = t.choice ?? 'skip'
  let bytes = 0
  const waiting = (on: boolean, otherwise?: string) => progress(bytes, undefined, { note: on ? WAITING_NOTE : otherwise })
  progress(0, tree.bytes, { files: tree.files.length, filesDone: 0, note: 'Making the folders on the PC…' })
  await waitUntilFree(() => api.status(deviceId, sid), signal, (on) => waiting(on, 'Making the folders on the PC…'))
  const start = await api.start(deviceId, sid, t.folder, tree, choice)
  const plan = conflictPlan(os, t.folder, tree, start.skip, 'skip')!
  const total = plan.send.reduce((s, p) => s + p.file.size, 0)
  const left = plan.skipped ? `${count(plan.skipped)} already there, left out` : undefined
  progress(0, total, {
    files: plan.send.length,
    filesDone: 0,
    note: left,
    warning: timeWarning(total, start.seconds_left) ?? undefined,
  })
  const failed: string[] = []
  let inARow = 0
  let done = 0
  try {
    for (const p of plan.send) {
      if (signal.aborted) throw cancelledError('Upload')
      progress(bytes, total, { current: p.path, currentPct: 0 })
      try {
        await retryWhileBusy(
          () =>
            api.upload(deviceId, sid, p.folder, p.file, {
              name: p.name,
              batch: start.upload_id,
              signal,
              onProgress: (loaded, size) =>
                progress(bytes + loaded, total, { currentPct: size ? Math.min(100, Math.round((loaded / size) * 100)) : 0 }),
            }),
          signal,
          (on) => waiting(on, left),
          { stepsMs: api.busySteps },
        )
        inARow = 0
      } catch (e) {
        if (isCancelled(e) || isSessionEnded(e) || isBusy(e)) throw e
        failed.push(`${p.path} (${filesErrorText(e)})`)
        inARow += 1
        if (inARow >= MAX_FAILS_IN_A_ROW) {
          await api.finish(deviceId, sid, start.upload_id, false).catch(() => undefined)
          throw new ApiError(
            0,
            `The upload stopped: ${inARow} files in a row failed (last: ${failed[failed.length - 1]}). ${done - failed.length + 1} of ${plan.send.length} files went up before.`,
            'too_many_failures',
          )
        }
      }
      bytes += p.file.size
      done += 1
      progress(bytes, total, { filesDone: done })
    }
  } catch (e) {
    if ((e as ApiError | undefined)?.code !== 'too_many_failures')
      await api.finish(deviceId, sid, start.upload_id, true).catch(() => undefined)
    throw e
  }
  await api.finish(deviceId, sid, start.upload_id, false)
  progress(total, total, { current: undefined, currentPct: undefined, note: left })
  if (failed.length) {
    const more = failed.length > 3 ? ` and ${failed.length - 3} more` : ''
    throw new ApiError(0, `${failed.length} of ${plan.send.length} files failed: ${failed.slice(0, 3).join('; ')}${more}`, 'some_failed')
  }
  return 'done'
}

/** How long a big .zip handed to the browser may stay unfetched before Orbit says so. */
const ZIP_START_MS = 10_000

/** Lets the browser save a link itself (its download bar shows it). */
export function browserSave(url: string, name: string): void {
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
}

/**
 * Downloads a pick as one .zip: the server counts it (limits), then builds the .zip while it reads the files. Up to
 * BROWSER_DOWNLOAD_BYTES it comes through memory and is saved with its name; bigger ones go to the browser's own
 * download. It starts when the PC's tunnel is free. The server's counters give the progress (files and bytes);
 * Cancel stops the server side too.
 */
export async function runZipDownload(
  deviceId: number,
  sid: string,
  t: Transfer,
  signal: AbortSignal,
  progress: TransferProgress,
  deps: {
    plan: typeof filesApi.zip
    poll: typeof filesApi.zipProgress
    cancel: typeof filesApi.zipCancel
    status: typeof filesApi.status
    fetchBlob: typeof downloadFile
    save: typeof saveBlob
    browser: typeof browserSave
    pollMs?: number
  } = {
    plan: filesApi.zip,
    poll: filesApi.zipProgress,
    cancel: filesApi.zipCancel,
    status: filesApi.status,
    fetchBlob: downloadFile,
    save: saveBlob,
    browser: browserSave,
  },
): Promise<'done'> {
  const every = deps.pollMs ?? 800
  progress(0, 0, { note: 'Counting the files on the PC…' })
  const job = await deps.plan(deviceId, sid, t.folder, t.names ?? [])
  const stopServer = () => void deps.cancel(deviceId, sid, job.zip_id).catch(() => undefined)
  if (signal.aborted) {
    stopServer()
    throw cancelledError('Download')
  }
  progress(0, job.bytes, {
    name: job.name,
    files: job.files,
    filesDone: 0,
    note: undefined,
    warning: timeWarning(job.bytes, job.seconds_left) ?? undefined,
  })
  signal.addEventListener('abort', stopServer, { once: true })
  const waiting = (on: boolean) => progress(0, job.bytes, { note: on ? WAITING_NOTE : undefined })
  const poll = async () => {
    const j = await deps.poll(deviceId, sid, job.zip_id)
    progress(j.bytes_done, j.bytes, { filesDone: j.files_done })
    return j
  }
  // After a break: the server says why (a 410 means the session ended, and the page must know).
  const why = async (e: unknown): Promise<never> => {
    if (isCancelled(e) || signal.aborted) throw cancelledError('Download')
    if (isBusy(e)) throw e
    const j = await poll().catch((pe: unknown) => {
      if (isSessionEnded(pe)) throw pe
      return null
    })
    throw new ApiError(0, j?.error ?? filesErrorText(e, 'The download stopped'), 'zip_failed')
  }
  const ended = (j: ZipJob | null) => {
    if (j && j.skipped) progress(job.bytes, job.bytes, { note: `${count(j.skipped)} could not be read: see _skipped.txt in the .zip` })
  }
  const url = zipUrl(deviceId, sid, job.zip_id)
  try {
    if (job.bytes > BROWSER_DOWNLOAD_BYTES) {
      // The browser saves it: start only when the tunnel is free, so its request is never refused.
      await waitUntilFree(() => deps.status(deviceId, sid), signal, waiting)
      deps.browser(url, job.name)
      const since = Date.now()
      for (;;) {
        await wait(every, signal, 'Download')
        const j = await poll()
        if (j.state === 'done') {
          ended(j)
          return 'done'
        }
        if (j.state === 'failed' || j.state === 'cancelled') await why(new ApiError(0, j.error ?? 'The download stopped'))
        if (j.state === 'ready' && Date.now() - since > ZIP_START_MS)
          throw new ApiError(0, 'The browser did not start the download: try again', 'zip_failed')
      }
    }
    let timer: ReturnType<typeof setInterval> | undefined
    let blob: Blob
    try {
      blob = await retryWhileBusy(
        () => {
          clearInterval(timer)
          timer = setInterval(() => void poll().catch(() => undefined), every)
          return deps.fetchBlob(url, { signal })
        },
        signal,
        waiting,
      )
    } catch (e) {
      return await why(e)
    } finally {
      clearInterval(timer)
    }
    deps.save(blob, job.name)
    ended(await poll().catch(() => null))
    return 'done'
  } finally {
    signal.removeEventListener('abort', stopServer)
  }
}
