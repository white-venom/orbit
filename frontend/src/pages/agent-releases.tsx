// Admin → Agent updates → Releases (super admins): upload a release bundle that was built and signed on the host PC
// (New-OrbitRelease.ps1), the history of every agent version with its update package and installer zip, which
// installer new installs get ("Use for new installs"), and per-version downloads and 1-hour links. The server only
// checks signatures; it never signs anything.
import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Check, Download, Link2, PackagePlus, Rocket, Upload } from 'lucide-react'
import { absoluteTime, clockTime, relativeTime } from '@/lib/format'
import { formatSize } from '@/lib/agent-updates'
import { copyText, linkUrl } from '@/lib/install-agent'
import { isStepUpCancelled } from '@/lib/step-up'
import {
  agentReleases,
  installerStatus,
  MAX_RELEASE_BYTES,
  RELEASE_HELP,
  RELEASES_QUERY_KEY,
  releaseInstallerDownloadUrl,
  releaseInstallerLink,
  rollOut,
  rollOutLines,
  rollOutPreview,
  setInstallerVersion,
  shortHash,
  sourceLabel,
  updateStatus,
  uploadRelease,
  validateReleaseFile,
  versionFromFileName,
  versionSortKey,
  type AgentRelease,
  type ReleaseUploadResult,
} from '@/lib/agent-releases'
import { Card, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Dialog } from '@/components/ui/dialog'
import { Banner, EmptyState, ErrorState } from '@/components/ui/feedback'
import { Field, Input } from '@/components/ui/form'
import { Popover } from '@/components/ui/popover'
import { PlatformBadge } from '@/components/platform-badge'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : 'Something went wrong'
}

function saveFrom(url: string, filename: string) {
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
}

function When({ ts, by }: { ts: string | null; by?: string | null }) {
  if (!ts) return <span className="text-subtle">Not known</span>
  return (
    <span className="flex flex-col leading-tight">
      <Tooltip content={absoluteTime(ts)}>
        <span tabIndex={0} className="w-fit rounded-sm text-muted">
          {relativeTime(ts)}
        </span>
      </Tooltip>
      {by ? <span className="text-xs text-subtle">by {by}</span> : null}
    </span>
  )
}

function Notes({ version, notes }: { version: string; notes: string }) {
  if (!notes) return <span className="text-subtle">None</span>
  return (
    <Popover
      title={`Notes for ${version}`}
      trigger={
        <button
          type="button"
          title={notes}
          className="block w-full truncate rounded-sm text-left text-muted decoration-dotted underline-offset-2 hover:text-text hover:underline"
        >
          {notes}
        </button>
      }
    >
      <p className="whitespace-pre-wrap break-words px-3 py-2">{notes}</p>
    </Popover>
  )
}

// ---------------------------------------------------------------------------------------------- upload

function UploadDialog({ onClose, maxBytes }: { onClose: () => void; maxBytes: number }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [file, setFile] = useState<File | null>(null)
  const [fileError, setFileError] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<ReleaseUploadResult | null>(null)
  const [progress, setProgress] = useState<{ loaded: number; total: number } | null>(null)
  const [rolling, setRolling] = useState(false)
  const abort = useRef<AbortController | null>(null)

  const upload = useMutation({
    mutationFn: () => {
      abort.current = new AbortController()
      return uploadRelease(file as File, (loaded, total) => setProgress({ loaded, total }), abort.current.signal)
    },
    onSuccess: (r) => {
      setProgress(null)
      setResult(r)
      void qc.invalidateQueries({ queryKey: RELEASES_QUERY_KEY })
      void qc.invalidateQueries({ queryKey: ['agent-updates'] })
      void qc.invalidateQueries({ queryKey: ['agent-installer'] })
      toast.success(r.message)
    },
    onError: (e) => {
      setProgress(null)
      if (!isStepUpCancelled(e)) setError(errorText(e))
    },
  })

  const pick = (f: File | null) => {
    setFile(f)
    setResult(null)
    setError(null)
    setFileError(f ? validateReleaseFile(f, maxBytes) : null)
  }
  const submit = () => {
    const problem = validateReleaseFile(file, maxBytes)
    setFileError(problem)
    setError(null)
    setResult(null)
    if (!problem) upload.mutate()
  }
  const close = () => {
    abort.current?.abort()
    onClose()
  }
  const pct = progress && progress.total ? Math.round((progress.loaded / progress.total) * 100) : 0
  const named = file ? versionFromFileName(file.name) : null

  if (result && rolling) {
    return <RollOutDialog version={result.version} onClose={onClose} onBack={() => setRolling(false)} />
  }

  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? close() : undefined)}
      size="detail"
      title="Upload a release"
      description={RELEASE_HELP}
      footer={
        result ? (
          result.can_roll_out ? (
            // Request 142: an upload alone changes nothing on the PCs; the admin chooses what happens next.
            <>
              <Button onClick={onClose}>Upload only</Button>
              <Button variant="primary" icon={<Rocket />} onClick={() => setRolling(true)}>
                Roll out to all PCs
              </Button>
            </>
          ) : (
            <Button variant="primary" onClick={onClose}>
              Done
            </Button>
          )
        ) : (
          <>
            <Button onClick={close}>{upload.isPending ? 'Stop upload' : 'Cancel'}</Button>
            <Button variant="primary" icon={<Upload />} onClick={submit} loading={upload.isPending}>
              Upload
            </Button>
          </>
        )
      }
    >
      <div className="flex flex-col gap-4">
        <Field
          label="Release file"
          error={fileError ?? undefined}
          help={
            file
              ? `${file.name} · ${formatSize(file.size)}${named ? ` · agent ${named}` : ''}`
              : `Orbit-Release-<version>.zip from New-OrbitRelease.ps1, at most ${Math.round(maxBytes / 1024 / 1024)} MB`
          }
        >
          {(p) => (
            <input
              {...p}
              type="file"
              accept=".zip,application/zip"
              disabled={upload.isPending}
              onChange={(e) => pick(e.target.files?.[0] ?? null)}
              className="block w-full text-sm text-muted file:mr-3 file:h-8 file:cursor-pointer file:rounded-md file:border file:border-border-strong file:bg-surface file:px-3 file:text-base file:font-medium file:text-text hover:file:bg-surface-2"
            />
          )}
        </Field>
        <ol className="flex list-decimal flex-col gap-1 pl-5 text-sm text-muted">
          <li>
            On the host PC, in the Orbit folder: <code className="font-mono text-[12.5px] text-text">.\infra\tools\New-OrbitRelease.ps1 -Notes "…"</code>
          </li>
          <li>Pick the Orbit-Release-&lt;version&gt;.zip it made (in the Orbit-releases folder of your user profile).</li>
          <li>Orbit checks every signature and hash. Nothing is installed on PCs until you roll the version out.</li>
        </ol>
        {progress ? (
          <div className="flex flex-col gap-1.5">
            <div
              role="progressbar"
              aria-label="Upload progress"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={pct}
              className="h-2 w-full overflow-hidden rounded-sm bg-surface-3"
            >
              <div className="h-full bg-primary transition-[width] duration-[120ms]" style={{ width: `${pct}%` }} />
            </div>
            <p className="text-xs text-muted">
              {pct < 100 ? `${formatSize(progress.loaded)} of ${formatSize(progress.total)} (${pct}%)` : 'Checking the signatures on the server…'}
            </p>
          </div>
        ) : null}
        {result ? (
          <div role="status" className="flex flex-col gap-1 rounded-md border border-border bg-ok-soft px-3 py-2.5 text-sm text-text">
            <p className="flex items-center gap-1.5 font-medium">
              <Check className="size-4 shrink-0 text-ok" aria-hidden />
              {result.message}
            </p>
            <p className="text-xs text-muted">
              Signed with key <span className="font-mono">{result.key_id}</span> · installer SHA-256{' '}
              <span className="font-mono">{shortHash(result.installer_sha256)}</span>
            </p>
          </div>
        ) : null}
        {result?.can_roll_out ? (
          <p className="text-sm text-muted">
            <span className="font-medium text-text">Upload only</span> keeps everything as it is: new installs and automatic
            updates stay on <span className="font-mono">{result.new_installs_version ?? 'the version they have'}</span>.{' '}
            <span className="font-medium text-text">Roll out to all PCs</span> makes {result.version} the version for new
            installs and lets automatic updates take it to every PC, pilot devices first.
          </p>
        ) : null}
        {error ? (
          <p role="alert" className="flex items-start gap-1.5 text-sm text-crit">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}

// ---------------------------------------------------------------------------------------------- roll out

/** "Roll out to all PCs" (request 142): how many PCs, trading PCs after the close, the pauses, pilot → all. */
function RollOutDialog({ version, onClose, onBack }: { version: string; onClose: () => void; onBack: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [error, setError] = useState<string | null>(null)
  const preview = useQuery({ queryKey: ['agent-roll-out', version], queryFn: () => rollOutPreview(version), staleTime: 0 })
  const go = useMutation({
    mutationFn: () => rollOut(version),
    onSuccess: (r) => {
      toast.success(r.message)
      void qc.invalidateQueries({ queryKey: RELEASES_QUERY_KEY })
      void qc.invalidateQueries({ queryKey: ['agent-updates'] })
      void qc.invalidateQueries({ queryKey: ['agent-installer'] })
      onClose()
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(errorText(e))
    },
  })
  const p = preview.data
  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? onClose() : undefined)}
      title={`Roll out ${version} to all PCs?`}
      footer={
        <>
          <Button onClick={onBack}>Back</Button>
          <Button variant="primary" icon={<Rocket />} onClick={() => go.mutate()} loading={go.isPending} disabled={!p?.ready}>
            Roll out to all PCs
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-3 text-sm">
        {preview.isLoading ? <p className="text-muted">Counting the PCs…</p> : null}
        {preview.isError ? <p role="alert" className="text-crit">{errorText(preview.error)}</p> : null}
        {p && !p.ready ? (
          <Banner kind="warn" icon={<AlertTriangle />} title="It can't be rolled out">
            {p.why_not}
          </Banner>
        ) : null}
        {p?.ready ? (
          <ul className="flex list-disc flex-col gap-1.5 pl-5 text-text" aria-label="What happens">
            {rollOutLines(p).map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        ) : null}
        <p className="text-xs text-subtle">Orbit asks “Confirm it’s you” first. Nothing restarts a PC.</p>
        {error ? (
          <p role="alert" className="flex items-start gap-1.5 text-crit">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}

// ---------------------------------------------------------------------------------------------- 1-hour link

function LinkDialog({ version, url, expires, copied, onClose }: { version: string; url: string; expires: string; copied: boolean; onClose: () => void }) {
  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? onClose() : undefined)}
      title={`1-hour link for installer ${version}`}
      description="Open it in a browser on the PC; it saves the installer zip to Downloads there. Anyone with the link can download it until it expires."
      footer={
        <Button variant="primary" onClick={onClose}>
          Done
        </Button>
      }
    >
      <div className="flex flex-col gap-1">
        <label htmlFor="release-link" className="text-sm font-medium text-text">
          Link for the PC
        </label>
        <Input id="release-link" readOnly value={url} className="font-mono text-[12.5px]" onFocus={(e) => e.currentTarget.select()} aria-describedby="release-link-help" />
        <p id="release-link-help" aria-live="polite" className="text-xs text-subtle">
          {copied ? 'Copied. ' : 'Select it and copy it by hand. '}
          It works for 1 hour, until {clockTime(expires)}, without signing in.
        </p>
      </div>
    </Dialog>
  )
}

// ---------------------------------------------------------------------------------------------- the card

export function ReleasesCard() {
  const q = useQuery({ queryKey: RELEASES_QUERY_KEY, queryFn: agentReleases, refetchInterval: 60_000, staleTime: 15_000 })
  const qc = useQueryClient()
  const toast = useToast()
  const [uploading, setUploading] = useState(false)
  const [link, setLink] = useState<{ version: string; url: string; expires: string; copied: boolean } | null>(null)
  const page = q.data

  const choose = useMutation({
    mutationFn: (version: string | null) => setInstallerVersion(version),
    onSuccess: (p, version) => {
      qc.setQueryData(RELEASES_QUERY_KEY, p)
      void qc.invalidateQueries({ queryKey: ['agent-installer'] })
      toast.success(version ? `New installs now get installer ${version}` : `New installs now get the newest installer (${p.installer_in_use ?? 'none yet'})`)
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(errorText(e))
    },
  })
  const makeLink = useMutation({
    mutationFn: (version: string) => releaseInstallerLink(version),
    onSuccess: async (l) => {
      const url = linkUrl(l.url, window.location)
      const copied = await copyText(url)
      setLink({ version: l.version, url, expires: l.expires_at, copied })
    },
    onError: (e) => toast.error(errorText(e)),
  })

  const cols: Column<AgentRelease>[] = [
    {
      key: 'version',
      header: 'Version',
      sort: (r) => versionSortKey(r.version),
      cell: (r) => (
        <span className="flex flex-col items-start gap-1 leading-tight">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="font-mono text-[12.5px] font-medium text-text">{r.version}</span>
            <PlatformBadge platform={r.platform} />
            {r.used_for_new_installs ? <StatusBadge status={{ kind: 'info', label: 'New installs' }} /> : null}
          </span>
          <span className="text-xs text-subtle">{sourceLabel(r.source)}</span>
        </span>
      ),
    },
    {
      key: 'built',
      header: 'Built',
      sort: (r) => (r.built_at ? Date.parse(r.built_at) : null),
      cell: (r) => <When ts={r.built_at ?? r.published_at} by={r.built_by ?? r.published_by} />,
      hideBelow: 'md',
    },
    {
      key: 'notes',
      header: 'Notes',
      fill: true,
      className: 'min-w-38',
      cell: (r) => <Notes version={r.version} notes={r.notes} />,
      hideBelow: 'lg',
    },
    {
      key: 'update',
      header: 'Update package',
      cell: (r) => <StatusBadge status={updateStatus(r)} />,
      hideBelow: 'md',
    },
    {
      key: 'installer',
      header: 'Installer zip',
      sort: (r) => (r.installer ? (r.installer.signed ? 2 : 1) : 0),
      cell: (r) => (
        <span className="flex flex-col items-start gap-1 leading-tight">
          <StatusBadge status={installerStatus(r)} />
          {r.installer ? (
            <Tooltip content={`SHA-256 ${r.installer.sha256}`}>
              <span tabIndex={0} className="rounded-sm text-xs text-subtle">
                {formatSize(r.installer.size_bytes)} · <span className="font-mono">{shortHash(r.installer.sha256)}</span>
              </span>
            </Tooltip>
          ) : null}
        </span>
      ),
    },
    { key: 'on', header: 'Devices on it', align: 'right', sort: (r) => r.devices_on, cell: (r) => <span className="tabular-nums">{r.devices_on}</span>, hideBelow: 'lg' },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      align: 'right',
      // One line per row (the three buttons used to stack, so every row was three buttons high, also on phones where
      // this column is off-screen): Download and the 1-hour link are icon buttons with a tooltip. The row with the
      // "New installs" badge has no "Use for new installs" button, also when new installs follow the newest (QA
      // 2026-10-04).
      // Linux releases: the Windows installer download and new-install choice don't apply to them.
      cell: (r) =>
        r.installer && r.platform !== 'linux' ? (
          <span className="inline-flex items-center justify-end gap-1.5">
            {!r.used_for_new_installs ? (
              <Button
                size="sm"
                icon={<PackagePlus />}
                onClick={() => choose.mutate(r.version)}
                loading={choose.isPending && choose.variables === r.version}
                aria-label={`Use installer ${r.version} for new installs`}
              >
                Use for new installs
              </Button>
            ) : null}
            <Tooltip content="Download the installer zip">
              <Button
                size="icon-sm"
                icon={<Download />}
                onClick={() => saveFrom(releaseInstallerDownloadUrl(r.version), r.installer?.filename ?? '')}
                aria-label={`Download installer ${r.version}`}
              />
            </Tooltip>
            <Tooltip content="Copy a 1-hour download link for a PC">
              <Button
                size="icon-sm"
                icon={<Link2 />}
                onClick={() => makeLink.mutate(r.version)}
                loading={makeLink.isPending && makeLink.variables === r.version}
                aria-label={`Copy a 1-hour link for installer ${r.version}`}
              />
            </Tooltip>
          </span>
        ) : null,
    },
  ]

  return (
    <Card role="region" aria-label="Releases">
      <CardHeader
        title="Releases"
        description={RELEASE_HELP}
        actions={
          <Button variant="primary" icon={<Upload />} onClick={() => setUploading(true)}>
            Upload release
          </Button>
        }
      />
      {q.isError && !page ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <>
          <div className="flex flex-col gap-2 border-b border-border p-3">
            {page?.warning ? (
              <Banner kind="warn" icon={<AlertTriangle />} title="Check the installer for new installs">
                {page.warning}
              </Banner>
            ) : null}
            <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted">
              <span>
                New installs (Install agent, 1-hour links, Orbit Setup) get{' '}
                <span className="font-mono font-medium text-text">{page?.installer_in_use ?? 'no installer yet'}</span>
                {page ? (page.installer_version && !page.warning ? ', chosen by a super admin.' : ', the newest.') : null}
              </span>
              {page?.installer_version ? (
                <Button size="sm" variant="ghost" onClick={() => choose.mutate(null)} loading={choose.isPending && choose.variables === null}>
                  Always use the newest
                </Button>
              ) : null}
            </p>
            {page?.trusted_key_ids.length ? (
              <p className="text-xs text-subtle">
                Trusted signing key{page.trusted_key_ids.length > 1 ? 's' : ''}: <span className="font-mono">{page.trusted_key_ids.join(', ')}</span>
              </p>
            ) : page ? (
              <p className="text-xs text-warn">No trusted signing key on the Orbit server yet: publish one version from the host PC first.</p>
            ) : null}
          </div>
          <DataTable
            caption="Agent releases"
            rows={page?.releases}
            loading={q.isLoading}
            columns={cols}
            rowKey={(r) => `${r.platform ?? 'windows'}-${r.version}`}
            initialSort={{ key: 'version', dir: 'desc' }}
            empty={
              <EmptyState title="No releases yet">
                Build one on the host PC with New-OrbitRelease.ps1, then use Upload release.
              </EmptyState>
            }
          />
        </>
      )}
      {uploading ? <UploadDialog onClose={() => setUploading(false)} maxBytes={page?.max_upload_bytes ?? MAX_RELEASE_BYTES} /> : null}
      {link ? <LinkDialog {...link} onClose={() => setLink(null)} /> : null}
    </Card>
  )
}
