// Remote → Files: Orbit's own file explorer for one PC (route /devices/:id/files). It opens one file session through
// MeshCentral (lib/files.ts, backend routers/files.py) after "Confirm it's you" and the PC's consent mode, then
// browses, uploads, downloads, renames and deletes like a desktop file explorer: an address bar with breadcrumbs (or
// a typed path), drives and the users' Desktop / Documents / Downloads on the left, a sortable list with multi-select,
// a toolbar, a right-click menu, keyboard keys, drag and drop, and a transfers panel with progress and cancel.
// Folders: "Upload folder" (or drop folders) recreates the tree on the PC, asking once about files already there;
// "Download as .zip" gets folders and picks as one .zip that the server builds while it reads the files.
// Every write and download is audited by the server. MeshCentral's own page stays one click away as a fallback.
import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type DragEvent,
  type FormEvent,
  type KeyboardEvent,
  type MouseEvent,
  type ReactNode,
} from 'react'
import { Link, useParams } from 'react-router-dom'
import * as Dropdown from '@radix-ui/react-dropdown-menu'
import * as P from '@radix-ui/react-popover'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowLeft,
  ArrowUp,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  CircleStop,
  Copy,
  Disc,
  Download,
  ExternalLink,
  File,
  FileArchive,
  FileCode,
  FileCog,
  FileImage,
  FileMusic,
  FilePlay,
  FileSpreadsheet,
  FileText,
  Folder,
  FolderOpen,
  FolderPlus,
  FolderUp,
  HardDrive,
  House,
  Monitor,
  Network,
  PanelLeft,
  Pencil,
  Presentation,
  RefreshCw,
  Trash2,
  TriangleAlert,
  Upload,
  Usb,
  X,
} from 'lucide-react'
import { ApiError } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { absoluteTime, clockTime } from '@/lib/format'
import { copyText } from '@/lib/install-agent'
import { useDevice } from '@/lib/queries'
import { remoteApi, remoteApplies, remoteBlocker } from '@/lib/remote'
import { isStepUpCancelled } from '@/lib/step-up'
import { useMedia } from '@/lib/use-media'
import { cn } from '@/lib/utils'
import {
  BROWSER_DOWNLOAD_BYTES,
  breadcrumbs,
  browserSave,
  closeOnExit,
  collapseCrumbs,
  downloadFile,
  downloadUrl,
  driveSpace,
  dropEntries,
  fileIcon,
  filesApi,
  filesErrorText,
  fileTypeLabel,
  folderUploadProblem,
  followBrowserDownload,
  formatSize,
  nameProblem,
  parentPath,
  retryWhileBusy,
  runFolderUpload,
  runZipDownload,
  sameName,
  saveBlob,
  selectionSummary,
  sortEntries,
  tidyTypedPath,
  TransferQueue,
  treeFromDirectoryPick,
  treeFromDrop,
  uploadClashes,
  uploadFile,
  waitUntilFree,
  WAITING_NOTE,
  type ConflictChoice,
  type FileEntry,
  type FilesListing,
  type FilesOs,
  type FilesSession,
  type IconKey,
  type NewTransfer,
  type SortKey,
  type SortState,
  type Transfer,
  type TransferKind,
  type TransferState,
  type UploadTree,
} from '@/lib/files'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Banner, EmptyState, Freshness, Skeleton } from '@/components/ui/feedback'
import { Field, Input } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'
import { Tooltip } from '@/components/ui/tooltip'

const ICONS: Record<IconKey, typeof File> = {
  drive: HardDrive,
  usb: Usb,
  network: Network,
  disc: Disc,
  folder: Folder,
  text: FileText,
  sheet: FileSpreadsheet,
  image: FileImage,
  archive: FileArchive,
  video: FilePlay,
  audio: FileMusic,
  code: FileCode,
  slides: Presentation,
  app: FileCog,
  file: File,
}

const PLACE_ICONS: Record<string, typeof File> = { Desktop: Monitor, Documents: FileText, Downloads: Download }

const menuItem =
  'flex cursor-pointer select-none items-center gap-2 rounded-sm px-2 py-1.5 text-sm text-text outline-none data-[disabled]:cursor-not-allowed data-[disabled]:opacity-50 data-[highlighted]:bg-surface-2 [&_svg]:size-4 [&_svg]:shrink-0 [&_svg]:text-subtle'

// ---- the file session ---------------------------------------------------------------------------------------

// One open request per device and attempt, shared by React's double-run of effects in development; a session
// nobody claimed (the page was left while it opened) is closed again.
const pendingOpens = new Map<string, Promise<FilesSession>>()
const claimed = new Set<string>()

function openShared(deviceId: number, attempt: number): Promise<FilesSession> {
  const key = `${deviceId}:${attempt}`
  let p = pendingOpens.get(key)
  if (!p) {
    p = filesApi.open(deviceId)
    pendingOpens.set(key, p)
    p.then(
      () => setTimeout(() => pendingOpens.delete(key), 3000),
      () => pendingOpens.delete(key),
    )
  }
  return p
}

type SessionState =
  | { status: 'idle' }
  | { status: 'opening' }
  | { status: 'open'; session: FilesSession }
  | { status: 'ended'; session: FilesSession | null; byUser: boolean }
  | { status: 'error'; error: unknown }

function useFilesSession(deviceId: number, enabled: boolean) {
  const [attempt, setAttempt] = useState(0)
  // What the open request of this device and attempt came to; until it answers, the session is "opening".
  const [outcome, setOutcome] = useState<{ key: string; value: SessionState } | null>(null)
  const current = useRef<FilesSession | null>(null)
  const key = `${deviceId}:${attempt}`
  const state: SessionState = !enabled
    ? { status: 'idle' }
    : outcome && outcome.key === key
      ? outcome.value
      : { status: 'opening' }

  useEffect(() => {
    if (!enabled) return
    let alive = true
    const k = `${deviceId}:${attempt}`
    openShared(deviceId, attempt).then(
      (s) => {
        if (alive) {
          claimed.add(s.session_id)
          current.current = s
          setOutcome({ key: k, value: { status: 'open', session: s } })
        } else {
          setTimeout(() => {
            if (!claimed.has(s.session_id)) void filesApi.close(deviceId, s.session_id).catch(() => undefined)
          }, 1500)
        }
      },
      (error: unknown) => {
        if (alive) setOutcome({ key: k, value: { status: 'error', error } })
      },
    )
    return () => {
      alive = false
      const s = current.current
      if (s) {
        current.current = null
        claimed.delete(s.session_id)
        void filesApi.close(deviceId, s.session_id).catch(() => undefined)
      }
    }
  }, [deviceId, attempt, enabled])

  // Leaving the page (tab closed, reload): end the session on the server too.
  useEffect(() => {
    const onHide = () => {
      const s = current.current
      if (s) closeOnExit(deviceId, s.session_id)
    }
    window.addEventListener('pagehide', onHide)
    return () => window.removeEventListener('pagehide', onHide)
  }, [deviceId])

  const session = state.status === 'open' ? state.session : null
  const endWith = useCallback((byUser: boolean) => {
    const s = current.current
    current.current = null
    if (s) claimed.delete(s.session_id)
    setOutcome((o) =>
      o && o.value.status === 'open' ? { key: o.key, value: { status: 'ended', session: o.value.session, byUser } } : o,
    )
    return s
  }, [])

  // MeshCentral ends the session at expires_at.
  useEffect(() => {
    if (!session) return
    const ms = Date.parse(session.expires_at) - Date.now()
    const t = setTimeout(() => endWith(false), Math.max(0, Math.min(ms, 2_147_000_000)))
    return () => clearTimeout(t)
  }, [session, endWith])

  const markEnded = useCallback(() => {
    endWith(false)
  }, [endWith])

  const end = useCallback(() => {
    const s = endWith(true)
    if (s) void filesApi.close(deviceId, s.session_id).catch(() => undefined)
  }, [deviceId, endWith])

  const reconnect = useCallback(() => setAttempt((a) => a + 1), [])
  return { state, markEnded, end, reconnect }
}

const isEnded = (e: unknown) => e instanceof ApiError && e.status === 410

function openErrorTitle(e: unknown): string {
  if (isStepUpCancelled(e)) return 'Not connected'
  const code = e instanceof ApiError ? e.code : undefined
  switch (code) {
    case 'consent_denied':
      return 'Access not allowed'
    case 'device_offline':
      return 'The PC is off or not connected'
    case 'no_mesh_link':
      return 'No remote-control link'
    case 'mesh_unavailable':
      return 'MeshCentral can’t be reached'
    case 'too_many_sessions':
      return 'Too many file sessions'
    case 'pc_timeout':
      return 'The PC did not answer'
    case 'forbidden':
      return 'No access'
    default:
      return 'Could not connect to the PC'
  }
}

// ---- transfers -----------------------------------------------------------------------------------------------

const TRANSFER_LABEL: Record<TransferState, string> = {
  queued: 'Waiting',
  running: '',
  done: 'Done',
  failed: 'Failed',
  cancelled: 'Cancelled',
  browser: 'Saving in your browser',
}

const TRANSFER_TITLE: Record<TransferKind, string> = {
  upload: 'Upload',
  download: 'Download',
  'upload-folder': 'Upload folder',
  'download-zip': 'Download .zip',
}
const TRANSFER_DOING: Record<TransferKind, string> = {
  upload: 'Uploading',
  download: 'Downloading',
  'upload-folder': 'Uploading folder',
  'download-zip': 'Downloading',
}
const TRANSFER_ICON: Record<TransferKind, typeof File> = {
  upload: Upload,
  download: Download,
  'upload-folder': FolderUp,
  'download-zip': FileArchive,
}

/** A transfer's line under its name, and for folders a second one (the file going now, or how it ended). */
function transferText(t: Transfer): { label: string; detail?: string } {
  const folder = t.kind === 'upload-folder' || t.kind === 'download-zip'
  const files = (n: number) => `${n.toLocaleString('en-US')} ${n === 1 ? 'file' : 'files'}`
  if (t.state === 'failed') return { label: t.error ?? TRANSFER_LABEL.failed }
  if (!folder) {
    if (t.state === 'running')
      return t.note ? { label: t.note } : { label: `${formatSize(t.loaded)} of ${formatSize(t.total)}` }
    if (t.state === 'done')
      return { label: `${formatSize(t.total)} ${t.kind === 'upload' ? `to ${t.folder}` : 'saved by your browser'}` }
    return { label: TRANSFER_LABEL[t.state] }
  }
  if (t.state === 'running') {
    if (t.files === undefined || (t.note && !t.total && !t.loaded)) return { label: t.note ?? 'Starting…' }
    const label = `${(t.filesDone ?? 0).toLocaleString('en-US')} of ${files(t.files)} · ${formatSize(t.loaded)} of ${formatSize(t.total)}`
    const now = t.current ? `Now: ${t.current}${t.currentPct !== undefined ? ` (${t.currentPct}%)` : ''}` : undefined
    return { label, detail: now ?? t.note }
  }
  if (t.state === 'done') {
    const where = t.kind === 'upload-folder' ? `to ${t.folder}` : 'saved by your browser'
    return { label: `${files(t.files ?? 0)}, ${formatSize(t.total)} ${where}`, detail: t.note }
  }
  return { label: TRANSFER_LABEL[t.state] }
}

// ---- the page --------------------------------------------------------------------------------------------------

export function DeviceFilesPage() {
  const { id } = useParams()
  const deviceId = Number(id)
  const q = useDevice(deviceId)
  const d = q.data
  const toast = useToast()
  // Decided once, when the device first loads: a later refresh (the PC looks offline for a moment) must not end an
  // open session.
  const [allowed, setAllowed] = useState<boolean | null>(null)
  const blocker = d ? (remoteApplies(d) ? remoteBlocker(d) : 'Files work only for PCs and servers with the Orbit agent') : null
  if (d && allowed === null) setAllowed(!blocker)
  const { state, markEnded, end, reconnect } = useFilesSession(deviceId, allowed === true)
  const hostname = d?.hostname ?? (state.status === 'open' ? state.session.hostname : `Device ${deviceId}`)

  const basic = useMutation({
    mutationFn: () => remoteApi.start(deviceId, { kinds: ['files'], view_only: false }),
    onSuccess: (s) => window.open(s.url, '_blank', 'noopener,noreferrer'),
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(filesErrorText(e, 'Could not open MeshCentral’s file page'))
    },
  })

  const session = state.status === 'open' ? state.session : state.status === 'ended' ? state.session : null
  const statusLine = (() => {
    if (state.status === 'open')
      return (
        <>
          <StatusBadge status={{ kind: 'ok', label: 'Connected' }} />
          <span>
            until <span className="font-medium text-text">{clockTime(state.session.expires_at)}</span>; ends after{' '}
            {state.session.idle_minutes} minutes unused
          </span>
        </>
      )
    if (state.status === 'opening' || (state.status === 'idle' && allowed !== false))
      return <StatusBadge status={{ kind: 'info', label: 'Connecting' }} />
    if (state.status === 'ended') return <StatusBadge status={{ kind: 'unknown', label: 'Not connected' }} />
    if (state.status === 'error') return <StatusBadge status={{ kind: 'crit', label: 'Not connected' }} />
    return null
  })()

  return (
    <div className="mx-auto flex h-full min-h-[560px] max-w-[1600px] flex-col">
      <Link to={`/devices/${deviceId}`} className="mb-3 inline-flex items-center gap-1 self-start text-sm text-muted hover:text-text">
        <ArrowLeft className="size-4" /> {hostname}
      </Link>
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0 flex-[1_1_18rem]">
          <h1 className="truncate text-xl font-semibold">
            Files on <span className="font-mono">{hostname}</span>
          </h1>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-sm text-muted" aria-live="polite">
            {statusLine}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {allowed ? (
            <Button size="sm" variant="ghost" icon={<ExternalLink />} loading={basic.isPending} onClick={() => basic.mutate()}>
              Open the basic MeshCentral view
            </Button>
          ) : null}
          {state.status === 'open' ? (
            <Button size="sm" variant="danger" icon={<CircleStop />} onClick={end}>
              End session
            </Button>
          ) : null}
        </div>
      </div>

      <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
        {!d && q.isLoading ? (
          <ConnectingBody text="Loading the device…" />
        ) : allowed === false || (d && blocker && state.status === 'idle') ? (
          <EmptyState icon={<TriangleAlert className="text-warn" />} title="Files can’t open for this device">
            {blocker ?? 'Remote control is not available for this device.'}
          </EmptyState>
        ) : state.status === 'error' ? (
          <EmptyState
            icon={<TriangleAlert className="text-crit" />}
            title={openErrorTitle(state.error)}
            action={
              <div className="flex flex-wrap justify-center gap-2">
                <Button size="sm" variant="primary" icon={<RefreshCw />} onClick={reconnect}>
                  Try again
                </Button>
              </div>
            }
          >
            {isStepUpCancelled(state.error) ? 'You closed “Confirm it’s you”.' : filesErrorText(state.error)}
          </EmptyState>
        ) : session ? (
          <Explorer
            key={session.session_id}
            deviceId={deviceId}
            session={session}
            ended={state.status === 'ended' ? { byUser: state.byUser } : null}
            onEnded={markEnded}
            onReconnect={reconnect}
          />
        ) : (
          <ConnectingBody
            text={`Connecting to ${hostname}… If the person at the PC must allow access, they see a prompt with your name now. Nobody answering means no after about a minute.`}
          />
        )}
      </Card>
    </div>
  )
}

function ConnectingBody({ text }: { text: string }) {
  return (
    <div className="flex flex-1 flex-col gap-3 p-4">
      <p className="text-sm text-muted" role="status">
        {text}
      </p>
      {Array.from({ length: 6 }, (_, i) => (
        <Skeleton key={i} className="h-7 w-full" />
      ))}
    </div>
  )
}

// ---- the explorer --------------------------------------------------------------------------------------------

type MenuTarget = { x: number; y: number; kind: 'selection' | 'background' }

function Explorer({
  deviceId,
  session,
  ended,
  onEnded,
  onReconnect,
}: {
  deviceId: number
  session: FilesSession
  ended: { byUser: boolean } | null
  onEnded: () => void
  onReconnect: () => void
}) {
  const os = session.os
  const sid = session.session_id
  const qc = useQueryClient()
  const toast = useToast()
  const { can } = useAuth()
  const coarse = useMedia('(pointer: coarse)')
  const wide = useMedia('(min-width: 768px)')
  const uid = useId()
  const tableRef = useRef<HTMLTableElement>(null)
  const fileInput = useRef<HTMLInputElement>(null)
  const folderInput = useRef<HTMLInputElement>(null)
  // React has no typed prop for it: the folder picker of every current browser.
  useEffect(() => folderInput.current?.setAttribute('webkitdirectory', ''), [])

  const [path, setPath] = useState(session.root)
  const [history, setHistory] = useState<string[]>([])
  const [sort, setSort] = useState<SortState>({ key: 'name', dir: 'asc' })
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [active, setActive] = useState(0)
  const [anchor, setAnchor] = useState(0)
  const [focused, setFocused] = useState(false)
  const [menu, setMenu] = useState<MenuTarget | null>(null)
  const [dragging, setDragging] = useState(false)
  const [newFolder, setNewFolder] = useState(false)
  const [renaming, setRenaming] = useState<FileEntry | null>(null)
  const [deleting, setDeleting] = useState<FileEntry[] | null>(null)
  const [replacing, setReplacing] = useState<{ files: File[]; replace: string[] } | null>(null)
  // A folder upload that meets files already on the PC: asked once (replace all / skip existing / cancel).
  const [folderAsk, setFolderAsk] = useState<{ tree: UploadTree; existing: string[]; folder: string } | null>(null)
  const [checkingFolder, setCheckingFolder] = useState(false)
  const [placesOpen, setPlacesOpen] = useState(false)
  const live = !ended

  const listKey = useCallback((p: string) => ['files', deviceId, sid, p] as const, [deviceId, sid])
  const listing = useQuery({
    queryKey: listKey(path),
    queryFn: () => filesApi.list(deviceId, sid, path),
    enabled: live,
    retry: false,
    staleTime: 10_000,
    refetchOnWindowFocus: false,
  })
  useEffect(() => {
    if (listing.error && isEnded(listing.error)) onEnded()
  }, [listing.error, onEnded])

  const data: FilesListing | undefined = listing.data
  const entries = useMemo(() => (data ? sortEntries(data.entries, sort) : []), [data, sort])
  const atTop = os === 'windows' && path === ''
  const canWrite = live && !atTop
  // Names that left the folder (a refresh) simply drop out of what is picked.
  const picked = useMemo(() => entries.filter((e) => selected.has(e.name)), [entries, selected])
  const pickedNames = useMemo(() => new Set(picked.map((e) => e.name)), [picked])
  const canDownload = live && picked.length > 0 && picked.every((e) => e.kind === 'file')
  const canZip = live && picked.length > 0 && picked.every((e) => e.kind !== 'drive')
  const canRename = live && picked.length === 1 && picked[0].kind !== 'drive'
  const canDelete = live && picked.length > 0 && picked.every((e) => e.kind !== 'drive')
  const parent = data ? data.parent : parentPath(os, path)
  const rowId = (i: number) => `${uid}-row-${i}`

  const failed = useCallback(
    (e: unknown, fallback: string) => {
      if (isEnded(e)) {
        onEnded()
        return
      }
      if (!isStepUpCancelled(e)) toast.error(filesErrorText(e, fallback))
    },
    [onEnded, toast],
  )

  const refresh = useCallback(
    (folder = path) => void qc.invalidateQueries({ queryKey: listKey(folder) }),
    [qc, listKey, path],
  )

  const go = useCallback(
    (p: string, remember = true) => {
      if (p === path) {
        refresh(p)
        return
      }
      if (remember) setHistory((h) => [...h.slice(-49), path])
      setPath(p)
      setSelected(new Set())
      setActive(0)
      setAnchor(0)
      setPlacesOpen(false)
    },
    [path, refresh],
  )
  const back = () => {
    const prev = history[history.length - 1]
    if (prev === undefined) return
    setHistory((h) => h.slice(0, -1))
    go(prev, false)
  }
  const up = () => {
    if (parent !== null && parent !== undefined) go(parent)
  }

  // ---- transfers (lib/files.ts TransferQueue: one at a time, the PC's agent runs one per session)

  const [queue] = useState(
    () =>
      new TransferQueue(async (t, signal, progress) => {
        if (t.kind === 'upload-folder') return runFolderUpload(deviceId, sid, os, t, signal, progress)
        if (t.kind === 'download-zip') return runZipDownload(deviceId, sid, t, signal, progress)
        // One transfer at a time per tunnel: a busy PC (another tab, or a big file the browser still saves) makes
        // the transfer wait, never fail.
        const waiting = (on: boolean) => progress(t.loaded, undefined, { note: on ? WAITING_NOTE : undefined })
        const status = () => filesApi.status(deviceId, sid)
        if (t.kind === 'upload' && t.file) {
          const file = t.file
          await retryWhileBusy(
            () => uploadFile(deviceId, sid, t.folder, file, { overwrite: t.overwrite, signal, onProgress: progress }),
            signal,
            waiting,
          )
          return 'done'
        }
        const url = downloadUrl(deviceId, sid, t.path)
        if (t.total > BROWSER_DOWNLOAD_BYTES) {
          // Very big files: the browser saves them itself (its download bar shows the progress). Start when the
          // tunnel is free, and keep this slot until the server has sent it all.
          await waitUntilFree(status, signal, waiting)
          browserSave(url, t.name)
          progress(0, undefined, { note: 'Saving in your browser: its download bar shows the progress' })
          await followBrowserDownload(status, signal)
          return 'browser'
        }
        const blob = await retryWhileBusy(() => downloadFile(url, { signal, onProgress: progress }), signal, waiting)
        saveBlob(blob, t.name)
        return 'done'
      }),
  )
  const transfers = useSyncExternalStore(queue.subscribe, queue.snapshot)
  // An upload shows up in its folder; a transfer that finds the session ended ends it here too.
  useEffect(
    () =>
      queue.onSettled((t, error) => {
        if (error && isEnded(error)) onEnded()
        // A folder upload that stopped half way still changed the folder.
        else if (t.kind === 'upload-folder' || (!error && t.kind === 'upload')) refresh(t.folder)
      }),
    [queue, refresh, onEnded],
  )
  useEffect(() => {
    queue.revive()
    return () => queue.dispose()
  }, [queue])
  // A session that ended takes the waiting transfers with it.
  useEffect(() => {
    if (ended) queue.stop('The file session ended')
  }, [ended, queue])

  const queueUploads = (files: File[], overwrite: Set<string>) =>
    queue.add(
      files.map<NewTransfer>((f) => ({
        kind: 'upload',
        name: f.name,
        folder: path,
        path: '',
        total: f.size,
        file: f,
        overwrite: overwrite.has(f.name),
      })),
    )
  const startUploads = (files: File[]) => {
    if (!canWrite) {
      toast.error(atTop ? 'Open a drive or a folder first, then upload into it' : 'The file session has ended')
      return
    }
    const tooBig = files.filter((f) => f.size > session.max_upload_bytes)
    if (tooBig.length) toast.error(`Files up to ${formatSize(session.max_upload_bytes)} can be uploaded: ${tooBig.map((f) => f.name).join(', ')}`)
    const ok = files.filter((f) => f.size <= session.max_upload_bytes)
    const clash = uploadClashes(os, ok.map((f) => f.name), data?.entries ?? [])
    if (clash.blocked.length) toast.error(`A folder with the same name is here: ${clash.blocked.join(', ')}`)
    const usable = ok.filter((f) => !clash.blocked.includes(f.name))
    if (clash.replace.length) setReplacing({ files: usable, replace: clash.replace })
    else queueUploads(usable, new Set())
  }

  const startDownloads = (items: FileEntry[]) => {
    queue.add(
      items
        .filter((e) => e.kind === 'file')
        .map<NewTransfer>((e) => ({ kind: 'download', name: e.name, folder: path, path: e.path, total: e.size ?? 0 })),
    )
  }

  // ---- folders (lib/files.ts runFolderUpload / runZipDownload)

  const queueFolder = (tree: UploadTree, choice: ConflictChoice, folder: string) =>
    queue.add([
      {
        kind: 'upload-folder',
        name: tree.roots.length === 1 ? tree.roots[0] : `${tree.roots.length} items`,
        folder,
        path: '',
        total: tree.bytes,
        files: tree.files.length,
        tree,
        choice,
      },
    ])

  const startFolderUpload = async (tree: UploadTree) => {
    const problem = !canWrite
      ? atTop
        ? 'Open a drive or a folder first, then upload into it'
        : 'The file session has ended'
      : folderUploadProblem(os, tree, {
          maxFiles: session.max_folder_files,
          maxBytes: session.max_folder_bytes,
          maxFileBytes: session.max_upload_bytes,
        })
    if (problem) {
      setCheckingFolder(false)
      toast.error(problem)
      return
    }
    const folder = path
    setCheckingFolder(true)
    try {
      const check = await filesApi.folderCheck(deviceId, sid, folder, tree)
      if (check.blocked.length) {
        const more = check.blocked.length > 5 ? ` and ${check.blocked.length - 5} more` : ''
        toast.error(`A file and a folder would have the same name: ${check.blocked.slice(0, 5).join(', ')}${more}. Rename one of them first.`)
      } else if (check.existing.length) setFolderAsk({ tree, existing: check.existing, folder })
      else queueFolder(tree, 'skip', folder)
    } catch (e) {
      failed(e, 'Could not check the folder on the PC')
    } finally {
      setCheckingFolder(false)
    }
  }

  const startZip = (items: FileEntry[]) => {
    if (!items.length || items.some((e) => e.kind === 'drive')) return
    const here = path.split(/[\\/]/).filter(Boolean).pop()?.replace(/:$/, '') || 'files'
    queue.add([
      {
        kind: 'download-zip',
        name: items.length === 1 && items[0].kind === 'folder' ? `${items[0].name}.zip` : `${here}.zip`,
        folder: path,
        path: '',
        total: 0,
        names: items.map((e) => e.name),
      },
    ])
  }

  // ---- actions

  const open = (e: FileEntry) => {
    if (e.kind === 'file') startDownloads([e])
    else go(e.path)
  }

  const selectOnly = (i: number) => {
    const e = entries[i]
    if (!e) return
    setSelected(new Set([e.name]))
    setActive(i)
    setAnchor(i)
  }
  const toggle = (i: number) => {
    const e = entries[i]
    if (!e) return
    setSelected((s) => {
      const n = new Set(s)
      if (n.has(e.name)) n.delete(e.name)
      else n.add(e.name)
      return n
    })
    setActive(i)
    setAnchor(i)
  }
  const range = (i: number) => {
    const [a, b] = anchor <= i ? [anchor, i] : [i, anchor]
    setSelected(new Set(entries.slice(a, b + 1).map((e) => e.name)))
    setActive(i)
  }
  const selectAll = () => setSelected(new Set(entries.map((e) => e.name)))

  const onRowClick = (ev: MouseEvent, i: number) => {
    const e = entries[i]
    if (coarse && !ev.ctrlKey && !ev.metaKey && !ev.shiftKey) {
      if (e.kind === 'file') toggle(i)
      else open(e)
      return
    }
    if (ev.shiftKey) range(i)
    else if (ev.ctrlKey || ev.metaKey) toggle(i)
    else selectOnly(i)
  }

  const onRowMenu = (ev: MouseEvent, i: number) => {
    ev.preventDefault()
    ev.stopPropagation()
    const e = entries[i]
    if (!selected.has(e.name)) selectOnly(i)
    else setActive(i)
    setMenu({ x: ev.clientX, y: ev.clientY, kind: 'selection' })
  }

  const onBackgroundMenu = (ev: MouseEvent) => {
    ev.preventDefault()
    setSelected(new Set())
    setMenu({ x: ev.clientX, y: ev.clientY, kind: 'background' })
  }

  const menuAtActive = () => {
    const el = document.getElementById(rowId(active))
    const r = el?.getBoundingClientRect() ?? tableRef.current?.getBoundingClientRect()
    if (!r) return
    if (entries[active] && !selected.has(entries[active].name)) selectOnly(active)
    setMenu({ x: r.left + 48, y: r.top + r.height / 2, kind: entries.length ? 'selection' : 'background' })
  }

  useEffect(() => {
    if (focused) document.getElementById(rowId(active))?.scrollIntoView({ block: 'nearest' })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, focused])

  const onKeyDown = (ev: KeyboardEvent<HTMLTableElement>) => {
    const n = entries.length
    const move = (i: number) => {
      const next = Math.max(0, Math.min(n - 1, i))
      if (ev.shiftKey) range(next)
      else selectOnly(next)
    }
    const mod = ev.ctrlKey || ev.metaKey
    if (ev.key === 'ArrowDown' && n) move(active + 1)
    else if (ev.key === 'ArrowUp' && ev.altKey) up()
    else if (ev.key === 'ArrowUp' && n) move(active - 1)
    else if (ev.key === 'ArrowLeft' && ev.altKey) back()
    else if (ev.key === 'Home' && n) move(0)
    else if (ev.key === 'End' && n) move(n - 1)
    else if (ev.key === ' ' && n) toggle(active)
    else if (ev.key === 'Enter') {
      const target = picked.length === 1 ? picked[0] : entries[active]
      if (target && picked.length <= 1) open(target)
      else if (canDownload) startDownloads(picked)
    } else if (ev.key === 'Backspace') {
      if (history.length) back()
      else up()
    } else if (ev.key === 'Delete' && canDelete) setDeleting(picked)
    else if (ev.key === 'F2' && canRename) setRenaming(picked[0])
    else if (ev.key === 'F5') refresh()
    else if (mod && (ev.key === 'a' || ev.key === 'A')) selectAll()
    else if (ev.key === 'Escape') setSelected(new Set())
    else if (ev.key === 'ContextMenu' || (ev.key === 'F10' && ev.shiftKey)) menuAtActive()
    else return
    ev.preventDefault()
  }

  // ---- drag and drop

  const hasFiles = (ev: DragEvent) => Array.from(ev.dataTransfer?.types ?? []).includes('Files')
  const onDragOver = (ev: DragEvent) => {
    if (!hasFiles(ev)) return
    ev.preventDefault()
    ev.dataTransfer.dropEffect = canWrite ? 'copy' : 'none'
    if (!dragging) setDragging(true)
  }
  const onDragLeave = (ev: DragEvent) => {
    if (ev.currentTarget.contains(ev.relatedTarget as Node | null)) return
    setDragging(false)
  }
  const onDrop = (ev: DragEvent) => {
    if (!hasFiles(ev)) return
    ev.preventDefault()
    setDragging(false)
    // Read the entries now: the browser empties the drop's list once this handler returns.
    const entries = dropEntries(ev.dataTransfer.items)
    if (entries.some((e) => e.isDirectory)) {
      // Folders (and any files dropped with them) go up as one folder upload.
      if (checkingFolder) {
        toast.error('The last folder is still being checked on the PC: drop this one again in a moment')
        return
      }
      if (!canWrite) {
        toast.error(atTop ? 'Open a drive or a folder first, then upload into it' : 'The file session has ended')
        return
      }
      setCheckingFolder(true)
      treeFromDrop(entries, session.max_folder_files).then(
        (tree) => void startFolderUpload(tree),
        (e: unknown) => {
          setCheckingFolder(false)
          toast.error(filesErrorText(e, 'The browser could not read the dropped folder'))
        },
      )
      return
    }
    startUploads(Array.from(ev.dataTransfer.files))
  }

  const toggleSort = (key: SortKey) =>
    setSort((s) => (s.key === key ? { key, dir: s.dir === 'asc' ? 'desc' : 'asc' } : { key, dir: key === 'modified' || key === 'size' ? 'desc' : 'asc' }))

  const copyPath = async (p: string) => {
    if (await copyText(p)) toast.success('Path copied')
    else toast.error('Could not copy the path')
  }

  const allSelected = entries.length > 0 && picked.length === entries.length
  const listError = listing.error
  const notFound = listError instanceof ApiError && listError.status === 404

  const places = (
    <Places
      os={os}
      session={session}
      path={path}
      drives={os === 'windows' && path === '' && data ? data.entries.filter((e) => e.kind === 'drive') : session.drives}
      onGo={go}
    />
  )

  return (
    <>
      {ended ? (
        <Banner
          kind="warn"
          icon={<TriangleAlert />}
          title={ended.byUser ? 'Session ended' : 'The file session ended'}
          className="m-3 mb-0"
          action={
            <Button size="sm" variant="primary" icon={<RefreshCw />} onClick={onReconnect}>
              Reconnect
            </Button>
          }
        >
          {ended.byUser
            ? 'You ended it. Reconnect to go on.'
            : 'It was unused for a while, its time ran out, or the PC went off. Reconnect to go on.'}
        </Banner>
      ) : null}

      {/* Navigation: back, up, refresh and the address bar. */}
      <div className="flex flex-wrap items-center gap-1 border-b border-border px-2 py-2 sm:flex-nowrap">
        <Tooltip content="Back (Backspace)">
          <Button variant="ghost" size="icon" aria-label="Back" icon={<ArrowLeft />} disabled={!history.length} onClick={back} />
        </Tooltip>
        <Tooltip content="Up one folder (Alt+Up)">
          <Button variant="ghost" size="icon" aria-label="Up one folder" icon={<ArrowUp />} disabled={parent === null || parent === undefined} onClick={up} />
        </Tooltip>
        <Tooltip content="Refresh (F5)">
          <Button
            variant="ghost"
            size="icon"
            aria-label="Refresh"
            icon={<RefreshCw className={listing.isFetching ? 'animate-spin' : undefined} />}
            disabled={!live}
            onClick={() => refresh()}
          />
        </Tooltip>
        <AddressBar os={os} path={path} onGo={go} disabled={!live} />
      </div>

      {/* Commands. */}
      <div className="flex flex-wrap items-center gap-1 border-b border-border px-2 py-1.5" role="toolbar" aria-label="File actions">
        {!wide ? (
          <P.Root open={placesOpen} onOpenChange={setPlacesOpen}>
            <P.Trigger asChild>
              <Button variant="ghost" size="sm" icon={<PanelLeft />}>
                Places
              </Button>
            </P.Trigger>
            <P.Portal>
              <P.Content
                side="bottom"
                align="start"
                sideOffset={6}
                collisionPadding={16}
                aria-label="Places"
                className="z-50 max-h-[min(28rem,var(--radix-popover-content-available-height))] w-72 max-w-[calc(100vw-32px)] overflow-y-auto rounded-md border border-border bg-surface p-1 shadow-pop"
              >
                {places}
              </P.Content>
            </P.Portal>
          </P.Root>
        ) : null}
        <ToolButton icon={<FolderPlus />} label="New folder" disabled={!canWrite} onClick={() => setNewFolder(true)} />
        <ToolButton icon={<Upload />} label="Upload" disabled={!canWrite} onClick={() => fileInput.current?.click()} />
        <ToolButton
          icon={<FolderUp />}
          label="Upload folder"
          disabled={!canWrite || checkingFolder}
          onClick={() => folderInput.current?.click()}
        />
        <ToolButton icon={<Download />} label="Download" disabled={!canDownload} onClick={() => startDownloads(picked)} />
        <ToolButton icon={<FileArchive />} label="Download as .zip" disabled={!canZip} onClick={() => startZip(picked)} />
        <ToolButton icon={<Pencil />} label="Rename" hint="F2" disabled={!canRename} onClick={() => setRenaming(picked[0])} />
        <ToolButton icon={<Trash2 />} label="Delete" hint="Delete" danger disabled={!canDelete} onClick={() => setDeleting(picked)} />
        {checkingFolder ? (
          <span className="px-2 text-xs text-muted" role="status">
            Checking the folder on the PC…
          </span>
        ) : null}
        <input
          ref={fileInput}
          type="file"
          multiple
          className="hidden"
          aria-hidden
          tabIndex={-1}
          onChange={(ev) => {
            const files = Array.from(ev.target.files ?? [])
            ev.target.value = ''
            startUploads(files)
          }}
        />
        <input
          ref={folderInput}
          type="file"
          multiple
          className="hidden"
          aria-hidden
          tabIndex={-1}
          data-folder-picker=""
          onChange={(ev) => {
            const files = Array.from(ev.target.files ?? [])
            ev.target.value = ''
            if (files.length) void startFolderUpload(treeFromDirectoryPick(files))
            else toast.error('Nothing to upload: the folder is empty')
          }}
        />
      </div>

      <div className="flex min-h-0 flex-1">
        {wide ? (
          <aside className="w-56 shrink-0 overflow-y-auto border-r border-border p-1 lg:w-60" aria-label="Places">
            {places}
          </aside>
        ) : null}

        <section
          className={cn('relative flex min-h-0 min-w-0 flex-1 flex-col', dragging && canWrite && 'outline outline-2 -outline-offset-2 outline-ring')}
          aria-label={`Content of ${path || 'This PC'}`}
          onDragOver={onDragOver}
          onDragEnter={onDragOver}
          onDragLeave={onDragLeave}
          onDrop={onDrop}
        >
          {dragging && canWrite ? (
            <div className="pointer-events-none absolute inset-x-0 top-10 z-10 flex justify-center">
              <p className="rounded-md border border-border bg-surface px-3 py-1.5 text-sm shadow-pop">
                Drop to upload to <span className="font-medium">{path}</span>
              </p>
            </div>
          ) : null}
          <div className="min-h-0 flex-1 overflow-auto" onContextMenu={live ? onBackgroundMenu : undefined}>
            <table
              ref={tableRef}
              role="grid"
              aria-label={`Files in ${path || 'This PC'}`}
              aria-multiselectable="true"
              aria-activedescendant={focused && entries.length ? rowId(active) : undefined}
              aria-rowcount={entries.length + 1}
              tabIndex={0}
              onKeyDown={onKeyDown}
              onFocus={() => setFocused(true)}
              onBlur={() => setFocused(false)}
              className="w-full table-fixed border-collapse text-sm outline-none"
            >
              <colgroup>
                <col className="w-10" />
                <col />
                <col className="hidden w-44 sm:table-column" />
                <col className="hidden w-40 lg:table-column" />
                <col className="w-24 sm:w-32" />
              </colgroup>
              <thead className="sticky top-0 z-[1] bg-surface-2 text-left text-xs font-medium text-muted">
                <tr className="h-9">
                  <th scope="col" className="px-3">
                    <input
                      type="checkbox"
                      aria-label="Select all"
                      className="size-4 accent-primary align-middle"
                      checked={allSelected}
                      disabled={!entries.length}
                      ref={(el) => {
                        if (el) el.indeterminate = picked.length > 0 && !allSelected
                      }}
                      onChange={() => (allSelected ? setSelected(new Set()) : selectAll())}
                    />
                  </th>
                  <SortHeader label="Name" k="name" sort={sort} onSort={toggleSort} />
                  <SortHeader label="Date modified" k="modified" sort={sort} onSort={toggleSort} className="hidden sm:table-cell" />
                  <SortHeader label="Type" k="type" sort={sort} onSort={toggleSort} className="hidden lg:table-cell" />
                  <SortHeader label="Size" k="size" sort={sort} onSort={toggleSort} align="right" />
                </tr>
              </thead>
              <tbody>
                {listing.isLoading
                  ? Array.from({ length: 6 }, (_, i) => (
                      <tr key={i} className="h-9">
                        <td colSpan={5} className="px-3">
                          <Skeleton className="h-4 w-full" />
                        </td>
                      </tr>
                    ))
                  : entries.map((e, i) => {
                      const isSel = selected.has(e.name)
                      const Icon = ICONS[fileIcon(e)]
                      const size = e.kind === 'drive' ? driveSpace(e) : e.kind === 'file' ? formatSize(e.size) : ''
                      return (
                        <tr
                          key={e.name}
                          id={rowId(i)}
                          aria-selected={isSel}
                          aria-rowindex={i + 2}
                          onClick={(ev) => onRowClick(ev, i)}
                          onDoubleClick={() => (coarse ? undefined : open(e))}
                          onContextMenu={live ? (ev) => onRowMenu(ev, i) : undefined}
                          className={cn(
                            'cursor-default select-none border-b border-border transition-colors duration-[120ms]',
                            coarse ? 'h-11' : 'h-9',
                            isSel ? 'bg-surface-3 shadow-[inset_2px_0_0_var(--primary)]' : 'hover:bg-surface-2',
                            focused && i === active && 'outline outline-2 -outline-offset-2 outline-ring',
                          )}
                        >
                          <td className="px-3" onClick={(ev) => ev.stopPropagation()}>
                            <input
                              type="checkbox"
                              aria-label={`Select ${e.name}`}
                              tabIndex={-1}
                              className="size-4 accent-primary align-middle"
                              checked={isSel}
                              onChange={() => toggle(i)}
                            />
                          </td>
                          <td className="min-w-0 pr-2">
                            <span className="flex min-w-0 items-center gap-2">
                              <Icon className="size-4 shrink-0 text-subtle" aria-hidden />
                              <span className={cn('truncate', e.kind !== 'file' && 'font-medium')} title={e.name}>
                                {e.kind === 'drive' ? `${fileTypeLabel(e)} (${e.name})` : e.name}
                              </span>
                            </span>
                          </td>
                          <td className="hidden truncate pr-2 text-muted sm:table-cell">{e.modified ? absoluteTime(e.modified) : ''}</td>
                          <td className="hidden truncate pr-2 text-muted lg:table-cell">{fileTypeLabel(e)}</td>
                          <td className="truncate pr-3 text-right tabular-nums text-muted">{size}</td>
                        </tr>
                      )
                    })}
              </tbody>
            </table>
            {!listing.isLoading && listError ? (
              notFound ? (
                <EmptyState
                  icon={<TriangleAlert className="text-warn" />}
                  title="Folder not found"
                  action={
                    <div className="flex flex-wrap justify-center gap-2">
                      {parent !== null && parent !== undefined ? (
                        <Button size="sm" icon={<ArrowUp />} onClick={up}>
                          Go up
                        </Button>
                      ) : null}
                      <Button size="sm" icon={<RefreshCw />} onClick={() => void listing.refetch()}>
                        Try again
                      </Button>
                    </div>
                  }
                >
                  {filesErrorText(listError)}
                </EmptyState>
              ) : isEnded(listError) ? null : (
                <EmptyState
                  icon={<TriangleAlert className="text-crit" />}
                  title="Could not open this folder"
                  action={
                    <Button size="sm" icon={<RefreshCw />} onClick={() => void listing.refetch()}>
                      Try again
                    </Button>
                  }
                >
                  {filesErrorText(listError)}
                </EmptyState>
              )
            ) : null}
            {!listing.isLoading && !listError && data && entries.length === 0 ? (
              <EmptyState icon={<FolderOpen />} title="This folder is empty">
                {canWrite ? 'Drop files or folders here, or use Upload.' : null}
              </EmptyState>
            ) : null}
          </div>

          <Transfers
            transfers={transfers}
            onCancel={(t) => queue.cancel(t.id)}
            onClear={() => queue.clearFinished()}
          />

          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-3 py-1.5 text-xs text-muted">
            <span aria-live="polite">{data ? selectionSummary(entries, pickedNames) : ''}</span>
            {data ? <Freshness asOf={data.as_of} /> : null}
          </div>
        </section>
      </div>

      <ContextMenu at={menu} onClose={() => setMenu(null)} returnFocus={() => tableRef.current?.focus()}>
        {menu?.kind === 'selection' && picked.length ? (
          <>
            {picked.length === 1 && picked[0].kind !== 'file' ? (
              <Dropdown.Item className={menuItem} onSelect={() => open(picked[0])}>
                <FolderOpen /> Open
              </Dropdown.Item>
            ) : null}
            {picked.every((e) => e.kind === 'file') ? (
              <Dropdown.Item className={menuItem} onSelect={() => startDownloads(picked)}>
                <Download /> Download{picked.length > 1 ? ` (${picked.length})` : ''}
              </Dropdown.Item>
            ) : null}
            {canZip ? (
              <Dropdown.Item className={menuItem} onSelect={() => startZip(picked)}>
                <FileArchive /> Download as .zip
              </Dropdown.Item>
            ) : null}
            {canRename ? (
              <Dropdown.Item className={menuItem} onSelect={() => setRenaming(picked[0])}>
                <Pencil /> Rename
              </Dropdown.Item>
            ) : null}
            {picked.length === 1 ? (
              <Dropdown.Item className={menuItem} onSelect={() => void copyPath(picked[0].path)}>
                <Copy /> Copy path
              </Dropdown.Item>
            ) : null}
            {canDelete ? (
              <>
                <Dropdown.Separator className="my-1 h-px bg-border" />
                <Dropdown.Item className={cn(menuItem, 'text-crit [&_svg]:text-crit')} onSelect={() => setDeleting(picked)}>
                  <Trash2 /> Delete
                </Dropdown.Item>
              </>
            ) : null}
          </>
        ) : (
          <>
            <Dropdown.Item className={menuItem} disabled={!canWrite} onSelect={() => setNewFolder(true)}>
              <FolderPlus /> New folder
            </Dropdown.Item>
            <Dropdown.Item className={menuItem} disabled={!canWrite} onSelect={() => fileInput.current?.click()}>
              <Upload /> Upload files
            </Dropdown.Item>
            <Dropdown.Item className={menuItem} disabled={!canWrite || checkingFolder} onSelect={() => folderInput.current?.click()}>
              <FolderUp /> Upload folder
            </Dropdown.Item>
            <Dropdown.Item className={menuItem} onSelect={() => refresh()}>
              <RefreshCw /> Refresh
            </Dropdown.Item>
            {path ? (
              <Dropdown.Item className={menuItem} onSelect={() => void copyPath(path)}>
                <Copy /> Copy this folder’s path
              </Dropdown.Item>
            ) : null}
          </>
        )}
      </ContextMenu>

      {newFolder ? (
        <NameDialog
          title={`New folder in ${path}`}
          label="Folder name"
          initial="New folder"
          submitLabel="Create"
          os={os}
          taken={(n) => (data?.entries ?? []).some((e) => sameName(os, e.name, n))}
          onClose={() => setNewFolder(false)}
          onSubmit={async (name) => {
            const made = await filesApi.mkdir(deviceId, sid, path, name)
            toast.success(`Folder “${made.name}” created`)
            refresh()
            setSelected(new Set([made.name]))
          }}
          onError={failed}
        />
      ) : null}

      {renaming ? (
        <NameDialog
          title={`Rename ${renaming.name}`}
          label="New name"
          initial={renaming.name}
          submitLabel="Rename"
          os={os}
          selectBase={renaming.kind === 'file'}
          taken={(n) => (data?.entries ?? []).some((e) => e.name !== renaming.name && sameName(os, e.name, n))}
          onClose={() => setRenaming(null)}
          onSubmit={async (name) => {
            const done = await filesApi.rename(deviceId, sid, path, renaming.name, name)
            toast.success(`Renamed to “${done.name}”`)
            refresh()
            setSelected(new Set([done.name]))
          }}
          onError={failed}
        />
      ) : null}

      {deleting ? (
        <DeleteDialog
          items={deleting}
          folder={path}
          onClose={() => setDeleting(null)}
          onConfirm={async () => {
            try {
              const folders = deleting.some((e) => e.kind === 'folder')
              const r = await filesApi.remove(
                deviceId,
                sid,
                path,
                deleting.map((e) => e.name),
                folders,
              )
              if (r.failed.length)
                toast.error(
                  `Not deleted (open in a program, or the PC refused): ${r.failed.join(', ')}${r.deleted.length ? `. Deleted ${r.deleted.length}.` : ''}`,
                )
              else toast.success(r.deleted.length === 1 ? `Deleted “${r.deleted[0]}”` : `Deleted ${r.deleted.length} items`)
              setSelected(new Set())
              refresh()
            } catch (e) {
              failed(e, 'Could not delete')
            } finally {
              setDeleting(null)
            }
          }}
        />
      ) : null}

      {replacing ? (
        <Dialog
          open
          onOpenChange={(o) => {
            if (!o) setReplacing(null)
          }}
          title={replacing.replace.length === 1 ? `Replace “${replacing.replace[0]}”?` : `Replace ${replacing.replace.length} files?`}
          description={`These are already in ${path}.`}
          footer={
            <>
              <Button onClick={() => setReplacing(null)}>Cancel</Button>
              <Button
                onClick={() => {
                  queueUploads(
                    replacing.files.filter((f) => !replacing.replace.includes(f.name)),
                    new Set(),
                  )
                  setReplacing(null)
                }}
              >
                Skip these
              </Button>
              <Button
                variant="danger-solid"
                onClick={() => {
                  queueUploads(replacing.files, new Set(replacing.replace))
                  setReplacing(null)
                }}
              >
                Replace
              </Button>
            </>
          }
        >
          <NameList names={replacing.replace} />
          <p className="mt-2 text-sm text-muted">Replacing overwrites the files on the PC. This can’t be undone.</p>
        </Dialog>
      ) : null}

      {folderAsk ? (
        <Dialog
          open
          onOpenChange={(o) => {
            if (!o) setFolderAsk(null)
          }}
          title={
            folderAsk.existing.length === 1
              ? '1 file is already on the PC'
              : `${folderAsk.existing.length.toLocaleString('en-US')} files are already on the PC`
          }
          description={`In ${folderAsk.folder}. Choose once for all of them.`}
          footer={
            <div className="flex flex-wrap justify-end gap-2">
              <Button onClick={() => setFolderAsk(null)}>Cancel</Button>
              <Button
                onClick={() => {
                  queueFolder(folderAsk.tree, 'skip', folderAsk.folder)
                  setFolderAsk(null)
                }}
              >
                Skip existing
              </Button>
              <Button
                variant="danger-solid"
                onClick={() => {
                  queueFolder(folderAsk.tree, 'replace', folderAsk.folder)
                  setFolderAsk(null)
                }}
              >
                Replace all
              </Button>
            </div>
          }
        >
          <NameList names={folderAsk.existing} />
          <p className="mt-2 text-sm text-muted">
            Replace all overwrites these files on the PC (this can’t be undone). Skip existing uploads only the new files.
          </p>
        </Dialog>
      ) : null}

      {/* Staff without the right never get here (the route checks remote.control); this keeps the page honest. */}
      {!can('remote.control') ? <p className="sr-only">You don’t have the right to change files.</p> : null}
    </>
  )
}

// ---- pieces ---------------------------------------------------------------------------------------------------

function ToolButton({
  icon,
  label,
  hint,
  danger,
  disabled,
  onClick,
}: {
  icon: ReactNode
  label: string
  hint?: string
  danger?: boolean
  disabled?: boolean
  onClick: () => void
}) {
  return (
    <Tooltip content={hint ? `${label} (${hint})` : label}>
      <Button
        variant="ghost"
        size="sm"
        icon={icon}
        aria-label={label}
        disabled={disabled}
        onClick={onClick}
        className={cn(danger && !disabled && 'text-crit hover:bg-crit-soft hover:text-crit')}
      >
        <span className="hidden sm:inline">{label}</span>
      </Button>
    </Tooltip>
  )
}

function SortHeader({
  label,
  k,
  sort,
  onSort,
  className,
  align,
}: {
  label: string
  k: SortKey
  sort: SortState
  onSort: (k: SortKey) => void
  className?: string
  align?: 'right'
}) {
  const on = sort.key === k
  const Icon = sort.dir === 'asc' ? ChevronUp : ChevronDown
  return (
    <th
      scope="col"
      aria-sort={on ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}
      className={cn('font-medium', align === 'right' ? 'pr-3 text-right' : 'pr-2', className)}
    >
      <button
        type="button"
        onClick={() => onSort(k)}
        className={cn('inline-flex items-center gap-1 rounded-sm py-1 hover:text-text', align === 'right' && 'flex-row-reverse')}
      >
        {label}
        {on ? <Icon className="size-3.5" aria-hidden /> : <span className="size-3.5" aria-hidden />}
      </button>
    </th>
  )
}

function AddressBar({ os, path, onGo, disabled }: { os: FilesOs; path: string; onGo: (p: string) => void; disabled?: boolean }) {
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState(path)
  const narrow = useMedia('(max-width: 639px)')
  const crumbs = breadcrumbs(os, path)
  const shown = collapseCrumbs(crumbs, narrow ? 3 : 8)
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (editing) {
      inputRef.current?.focus()
      inputRef.current?.select()
    }
  }, [editing])

  if (editing)
    return (
      <form
        className="min-w-0 flex-[1_1_100%] sm:flex-1"
        onSubmit={(ev: FormEvent) => {
          ev.preventDefault()
          setEditing(false)
          onGo(tidyTypedPath(os, text))
        }}
      >
        <Input
          ref={inputRef}
          aria-label="Folder path"
          className="font-mono text-sm"
          value={text}
          onChange={(ev) => setText(ev.target.value)}
          onKeyDown={(ev) => {
            if (ev.key === 'Escape') {
              ev.preventDefault()
              setEditing(false)
            }
          }}
          onBlur={() => setEditing(false)}
          placeholder={os === 'windows' ? 'C:\\Users' : '/home'}
        />
      </form>
    )

  return (
    <div
      className="flex h-8 min-w-0 flex-[1_1_100%] items-center rounded-md border border-border-strong bg-surface pl-1 sm:flex-1 dark:bg-surface-2"
      onClick={(ev) => {
        if (!disabled && ev.target === ev.currentTarget) {
          setText(path)
          setEditing(true)
        }
      }}
    >
      <nav aria-label="Folder path" className="min-w-0 flex-1 overflow-hidden">
        <ol className="flex min-w-0 items-center">
          {shown.map((c, i) => (
            <li key={c ? c.path || 'top' : `gap-${i}`} className="flex min-w-0 items-center">
              {i > 0 ? <ChevronRight className="size-3.5 shrink-0 text-subtle" aria-hidden /> : null}
              {c ? (
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => onGo(c.path)}
                  aria-current={i === shown.length - 1 ? 'location' : undefined}
                  className={cn(
                    'max-w-[14rem] truncate rounded-sm px-1.5 py-0.5 text-sm hover:bg-surface-2',
                    i === shown.length - 1 ? 'font-medium text-text' : 'text-muted',
                  )}
                  title={c.path || 'This PC'}
                >
                  {c.label}
                </button>
              ) : (
                <span className="px-1 text-sm text-subtle">…</span>
              )}
            </li>
          ))}
        </ol>
      </nav>
      <Tooltip content="Type a path">
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Type a path"
          icon={<Pencil />}
          disabled={disabled}
          onClick={() => {
            setText(path)
            setEditing(true)
          }}
        />
      </Tooltip>
    </div>
  )
}

function Places({
  os,
  session,
  path,
  drives,
  onGo,
}: {
  os: FilesOs
  session: FilesSession
  path: string
  drives: FileEntry[]
  onGo: (p: string) => void
}) {
  const same = (a: string, b: string) => (os === 'windows' ? a.toLowerCase() === b.toLowerCase() : a === b)
  const item = (key: string, p: string, icon: ReactNode, label: ReactNode, sub?: ReactNode) => (
    <li key={key}>
      <button
        type="button"
        onClick={() => onGo(p)}
        aria-current={same(path, p) ? 'location' : undefined}
        className={cn(
          'flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left text-sm transition-colors duration-[120ms] [&_svg]:mt-0.5 [&_svg]:size-4 [&_svg]:shrink-0 [&_svg]:text-subtle',
          same(path, p) ? 'bg-surface-3 font-medium shadow-[inset_2px_0_0_var(--primary)]' : 'hover:bg-surface-2',
        )}
      >
        {icon}
        <span className="min-w-0">
          <span className="block truncate">{label}</span>
          {sub ? <span className="block truncate text-xs text-subtle">{sub}</span> : null}
        </span>
      </button>
    </li>
  )
  return (
    <div className="flex flex-col gap-3 py-1">
      <div>
        <p className="px-2 pb-1 text-xs font-medium uppercase tracking-[0.04em] text-subtle">{os === 'windows' ? 'This PC' : 'Computer'}</p>
        <ul className="flex flex-col">
          {os === 'windows'
            ? [
                item('top', '', <Monitor />, 'This PC'),
                ...drives.map((d) => {
                  const Icon = ICONS[fileIcon(d)]
                  return item(d.path, d.path, <Icon />, `${fileTypeLabel(d)} (${d.name})`, driveSpace(d))
                }),
              ]
            : [item('root', '/', <HardDrive />, '/ (root)')]}
        </ul>
      </div>
      {session.places.map((g) => (
        <div key={g.home}>
          <p className="flex items-center gap-2 px-2 pb-1 text-xs font-medium text-subtle">
            <span className="truncate uppercase tracking-[0.04em]">{g.user}</span>
            {g.signed_in ? <StatusBadge status={{ kind: 'ok', label: 'Signed in' }} /> : null}
          </p>
          <ul className="flex flex-col">
            {item(`${g.home}-home`, g.home, <House />, 'Home folder')}
            {g.folders.map((f) => {
              const Icon = PLACE_ICONS[f.label] ?? Folder
              return item(f.path, f.path, <Icon />, f.label)
            })}
          </ul>
        </div>
      ))}
    </div>
  )
}

function ContextMenu({
  at,
  onClose,
  returnFocus,
  children,
}: {
  at: MenuTarget | null
  onClose: () => void
  returnFocus: () => void
  children: ReactNode
}) {
  return (
    <Dropdown.Root
      open={!!at}
      modal={false}
      onOpenChange={(o) => {
        if (!o) onClose()
      }}
    >
      {/* An invisible anchor where the right-click happened. */}
      <Dropdown.Trigger asChild>
        <span aria-hidden tabIndex={-1} style={{ position: 'fixed', left: at?.x ?? 0, top: at?.y ?? 0, width: 1, height: 1 }} />
      </Dropdown.Trigger>
      <Dropdown.Portal>
        <Dropdown.Content
          align="start"
          side="bottom"
          sideOffset={2}
          collisionPadding={16}
          aria-label="File actions"
          onCloseAutoFocus={(ev) => {
            ev.preventDefault()
            returnFocus()
          }}
          className="z-50 w-60 max-w-[calc(100vw-32px)] rounded-md border border-border bg-surface p-1 shadow-pop"
        >
          {children}
        </Dropdown.Content>
      </Dropdown.Portal>
    </Dropdown.Root>
  )
}

function NameList({ names }: { names: string[] }) {
  const shown = names.slice(0, 6)
  return (
    <ul className="flex flex-col gap-0.5 text-sm text-text">
      {shown.map((n) => (
        <li key={n} className="truncate font-mono" title={n}>
          {n}
        </li>
      ))}
      {names.length > shown.length ? <li className="text-muted">and {names.length - shown.length} more</li> : null}
    </ul>
  )
}

function DeleteDialog({
  items,
  folder,
  onClose,
  onConfirm,
}: {
  items: FileEntry[]
  folder: string
  onClose: () => void
  onConfirm: () => Promise<void>
}) {
  const [busy, setBusy] = useState(false)
  const folders = items.filter((e) => e.kind === 'folder').length
  const title = items.length === 1 ? `Delete “${items[0].name}”?` : `Delete ${items.length} items from ${folder.split(/[\\/]/).filter(Boolean).pop() ?? folder}?`
  return (
    <ConfirmDialog
      open
      onOpenChange={(o) => {
        if (!o && !busy) onClose()
      }}
      title={title}
      confirmLabel="Delete"
      loading={busy}
      onConfirm={() => {
        setBusy(true)
        void onConfirm().finally(() => setBusy(false))
      }}
      body={
        <div className="flex flex-col gap-2">
          {items.length > 1 ? <NameList names={items.map((e) => e.name)} /> : null}
          {folders ? <p>Folders are deleted with everything in them.</p> : null}
          <p>Files deleted on the PC don’t go to its Recycle Bin. This can’t be undone.</p>
        </div>
      }
    />
  )
}

function NameDialog({
  title,
  label,
  initial,
  submitLabel,
  os,
  selectBase,
  taken,
  onClose,
  onSubmit,
  onError,
}: {
  title: string
  label: string
  initial: string
  submitLabel: string
  os: FilesOs
  selectBase?: boolean
  taken: (name: string) => boolean
  onClose: () => void
  onSubmit: (name: string) => Promise<void>
  onError: (e: unknown, fallback: string) => void
}) {
  const [name, setName] = useState(initial)
  const [busy, setBusy] = useState(false)
  const [serverError, setServerError] = useState<string | null>(null)
  const [touched, setTouched] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => {
    const el = inputRef.current
    if (!el) return
    el.focus()
    const dot = initial.lastIndexOf('.')
    if (selectBase && dot > 0) el.setSelectionRange(0, dot)
    else el.select()
  }, [initial, selectBase])
  const problem = nameProblem(os, name) ?? (name.trim() !== initial && taken(name.trim()) ? 'There is already a file or folder with this name here' : null)
  const shown = touched || name !== initial ? (problem ?? serverError) : serverError

  const submit = async (ev: FormEvent) => {
    ev.preventDefault()
    setTouched(true)
    if (problem) return
    if (name.trim() === initial) {
      onClose()
      return
    }
    setBusy(true)
    setServerError(null)
    try {
      await onSubmit(name.trim())
      onClose()
    } catch (e) {
      if (e instanceof ApiError && (e.status === 409 || e.status === 422)) setServerError(e.message)
      else {
        onError(e, `Could not ${submitLabel.toLowerCase()}`)
        if (isEnded(e)) onClose()
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(o) => {
        if (!o && !busy) onClose()
      }}
      title={title}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button variant="primary" type="submit" form="orbit-files-name" loading={busy}>
            {submitLabel}
          </Button>
        </>
      }
    >
      <form id="orbit-files-name" onSubmit={(ev) => void submit(ev)}>
        <Field label={label} error={shown}>
          {(p) => (
            <Input
              {...p}
              ref={inputRef}
              value={name}
              autoComplete="off"
              spellCheck={false}
              onChange={(ev) => {
                setName(ev.target.value)
                setServerError(null)
              }}
            />
          )}
        </Field>
      </form>
    </Dialog>
  )
}

function Transfers({
  transfers,
  onCancel,
  onClear,
}: {
  transfers: Transfer[]
  onCancel: (t: Transfer) => void
  onClear: () => void
}) {
  const [open, setOpen] = useState(true)
  if (transfers.length === 0) return null
  const active = transfers.filter((t) => t.state === 'queued' || t.state === 'running').length
  const finished = transfers.length - active
  return (
    <div className="border-t border-border">
      <div className="flex items-center justify-between gap-2 px-3 py-1.5">
        <button
          type="button"
          className="inline-flex items-center gap-1 text-sm font-medium"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
        >
          {open ? <ChevronDown className="size-4" aria-hidden /> : <ChevronRight className="size-4" aria-hidden />}
          Transfers
          <span className="text-xs font-normal text-muted">
            {active ? `${active} in progress` : 'all finished'}
            {finished && active ? `, ${finished} finished` : ''}
          </span>
        </button>
        {finished ? (
          <Button size="sm" variant="ghost" onClick={onClear}>
            Clear finished
          </Button>
        ) : null}
      </div>
      {open ? (
        <ul className="max-h-48 overflow-y-auto px-3 pb-2" aria-label="Transfers">
          {transfers.map((t) => {
            const pct = t.total > 0 ? Math.min(100, Math.round((t.loaded / t.total) * 100)) : t.state === 'done' ? 100 : 0
            const Icon = TRANSFER_ICON[t.kind]
            const { label, detail } = transferText(t)
            return (
              <li key={t.id} className="flex items-center gap-2 border-b border-border py-1.5 last:border-b-0">
                <Icon className="size-4 shrink-0 text-subtle" aria-hidden />
                <div className="min-w-0 flex-1">
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="truncate text-sm" title={t.name}>
                      {TRANSFER_TITLE[t.kind]}: {t.name}
                    </span>
                    <span className={cn('shrink-0 text-xs tabular-nums', t.state === 'failed' ? 'text-crit' : 'text-muted')}>
                      {t.state === 'running' ? `${pct}%` : t.state === 'done' ? 'Done' : t.state === 'failed' ? 'Failed' : ''}
                    </span>
                  </div>
                  {t.state === 'running' || t.state === 'queued' ? (
                    <div
                      role="progressbar"
                      aria-label={`${TRANSFER_DOING[t.kind]} ${t.name}`}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={pct}
                      className="mt-1 h-1.5 w-full overflow-hidden rounded-sm bg-surface-3"
                    >
                      <div className="h-full bg-primary transition-[width] duration-[120ms]" style={{ width: `${pct}%` }} />
                    </div>
                  ) : null}
                  <p className={cn('truncate text-xs', t.state === 'failed' ? 'text-crit' : 'text-subtle')} title={label}>
                    {label}
                  </p>
                  {detail ? (
                    <p className="truncate text-xs text-subtle" title={detail}>
                      {detail}
                    </p>
                  ) : null}
                  {t.warning && (t.state === 'running' || t.state === 'queued') ? (
                    <p className="flex items-start gap-1 text-xs text-warn" role="note">
                      <TriangleAlert className="mt-px size-3.5 shrink-0" aria-hidden />
                      <span>{t.warning}</span>
                    </p>
                  ) : null}
                </div>
                {t.state === 'running' || t.state === 'queued' ? (
                  <Tooltip content="Cancel">
                    <Button variant="ghost" size="icon-sm" aria-label={`Cancel ${t.name}`} icon={<X />} onClick={() => onCancel(t)} />
                  </Tooltip>
                ) : null}
              </li>
            )
          })}
        </ul>
      ) : null}
    </div>
  )
}
