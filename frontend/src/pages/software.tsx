// Control → Software (req 28): the software library. Super admins upload installers (MSI or EXE, up to 2 GB) with
// their silent-install arguments; staff with "Install software" install them on the devices they manage. Each PC
// downloads the file once from Orbit, checks its SHA-256 and installs it silently as SYSTEM.
import { useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Download, Package, Upload } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { absoluteTime, relativeTime } from '@/lib/format'
import { jobPath } from '@/lib/jobs'
import { shortSha } from '@/lib/scripts'
import {
  DEFAULT_MSI_ARGS,
  deletePackage,
  formatBytes,
  installPackage,
  installSummary,
  kindFromFileName,
  listPackages,
  updatePackage,
  uploadPackage,
  validateUpload,
  type PackageKind,
  type PackageMeta,
  type SoftwarePackage,
} from '@/lib/software'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Banner, EmptyState, ErrorState, PageHeader } from '@/components/ui/feedback'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { DevicePicker } from '@/components/device-picker'
import { ExportButton } from '@/components/export/export-button'

const QUERY_KEY = ['software']
const ARGS_HELP = 'MSI: /qn /norestart. EXE: depends on the installer, for example /S, /VERYSILENT /NORESTART or /quiet /norestart.'
const DETECT_HELP = 'Optional. PCs where an installed program\'s name starts with this are skipped, for example "7-Zip 24".'

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : 'Something went wrong'
}

function FormError({ message }: { message: string | null }) {
  if (!message) return null
  return (
    <p role="alert" className="text-sm text-crit">
      {message}
    </p>
  )
}

// ---------------------------------------------------------------------------------------------- upload

function UploadDialog({ existing, onClose }: { existing: SoftwarePackage[]; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [file, setFile] = useState<File | null>(null)
  const [meta, setMeta] = useState<PackageMeta>({ name: '', version: '', kind: 'msi', install_args: DEFAULT_MSI_ARGS, detect_name: '', notes: '' })
  const [errors, setErrors] = useState<Partial<Record<keyof PackageMeta | 'file', string>>>({})
  const [error, setError] = useState<string | null>(null)
  const [progress, setProgress] = useState<{ loaded: number; total: number } | null>(null)
  const abort = useRef<AbortController | null>(null)
  const set = <K extends keyof PackageMeta>(k: K, v: PackageMeta[K]) => setMeta((m) => ({ ...m, [k]: v }))

  const pickFile = (f: File | null) => {
    setFile(f)
    if (!f) return
    const kind = kindFromFileName(f.name)
    setMeta((m) => ({
      ...m,
      kind: kind ?? m.kind,
      name: m.name || f.name.replace(/\.(msi|exe)$/i, ''),
      // The MSI default fits almost every MSI; an EXE needs its own switches.
      install_args: kind === 'exe' && m.install_args === DEFAULT_MSI_ARGS ? '' : kind === 'msi' && !m.install_args ? DEFAULT_MSI_ARGS : m.install_args,
    }))
  }

  const upload = useMutation({
    mutationFn: () => {
      abort.current = new AbortController()
      return uploadPackage(file as File, meta, (loaded, total) => setProgress({ loaded, total }), abort.current.signal)
    },
    onSuccess: (p) => {
      void qc.invalidateQueries({ queryKey: QUERY_KEY })
      toast.success(`Uploaded ${p.name} ${p.version} (SHA-256 ${shortSha(p.sha256)})`)
      onClose()
    },
    onError: (e) => {
      setProgress(null)
      setError(errorText(e))
    },
  })
  const submit = () => {
    const e = validateUpload(meta, file)
    const dup = existing.find(
      (p) => p.name.toLowerCase() === meta.name.trim().toLowerCase() && p.version.toLowerCase() === meta.version.trim().toLowerCase(),
    )
    if (dup && !e.version) e.version = `${dup.name} ${dup.version} is already in the library`
    setErrors(e)
    setError(null)
    if (Object.keys(e).length === 0) upload.mutate()
  }
  const close = () => {
    abort.current?.abort()
    onClose()
  }
  const pct = progress && progress.total ? Math.round((progress.loaded / progress.total) * 100) : 0

  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? close() : undefined)}
      size="detail"
      title="Upload an installer"
      description="MSI or EXE, up to 2 GB. Orbit keeps the file and its SHA-256; every PC checks the hash before it installs."
      footer={
        <>
          <Button onClick={close}>{upload.isPending ? 'Stop upload' : 'Cancel'}</Button>
          <Button variant="primary" icon={<Upload />} onClick={submit} loading={upload.isPending}>
            Upload
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field label="Installer file" error={errors.file} help={file ? `${file.name} · ${formatBytes(file.size)}` : 'A .msi or .exe file'}>
          {(p) => (
            <input
              {...p}
              type="file"
              accept=".msi,.exe"
              disabled={upload.isPending}
              onChange={(e) => pickFile(e.target.files?.[0] ?? null)}
              className="block w-full text-sm text-muted file:mr-3 file:h-8 file:cursor-pointer file:rounded-md file:border file:border-border-strong file:bg-surface file:px-3 file:text-base file:font-medium file:text-text hover:file:bg-surface-2"
            />
          )}
        </Field>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-[1fr_10rem_8rem]">
          <Field label="Name" error={errors.name}>
            {(p) => <Input {...p} value={meta.name} maxLength={120} onChange={(e) => set('name', e.target.value)} />}
          </Field>
          <Field label="Version" error={errors.version}>
            {(p) => <Input {...p} value={meta.version} maxLength={64} onChange={(e) => set('version', e.target.value)} />}
          </Field>
          <Field label="Type">
            {(p) => (
              <NativeSelect {...p} value={meta.kind} onChange={(e) => set('kind', e.target.value as PackageKind)}>
                <option value="msi">MSI</option>
                <option value="exe">EXE</option>
              </NativeSelect>
            )}
          </Field>
        </div>
        <Field label="Silent-install arguments" error={errors.install_args} help={ARGS_HELP}>
          {(p) => <Input {...p} className="font-mono" value={meta.install_args} maxLength={500} onChange={(e) => set('install_args', e.target.value)} />}
        </Field>
        <Field label="Skip PCs that already have" help={DETECT_HELP}>
          {(p) => <Input {...p} value={meta.detect_name} maxLength={255} onChange={(e) => set('detect_name', e.target.value)} />}
        </Field>
        <Field label="Notes">
          {(p) => <Input {...p} value={meta.notes} maxLength={2000} onChange={(e) => set('notes', e.target.value)} />}
        </Field>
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
              {pct < 100
                ? `${formatBytes(progress.loaded)} of ${formatBytes(progress.total)} (${pct}%)`
                : 'Checking the file on the server…'}
            </p>
          </div>
        ) : null}
        <FormError message={error} />
      </div>
    </Dialog>
  )
}

// ---------------------------------------------------------------------------------------------- edit

function EditDialog({ pkg, onClose }: { pkg: SoftwarePackage; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [form, setForm] = useState({
    name: pkg.name,
    version: pkg.version,
    install_args: pkg.install_args,
    detect_name: pkg.detect_name ?? '',
    notes: pkg.notes,
  })
  const [error, setError] = useState<string | null>(null)
  const save = useMutation({
    mutationFn: () => updatePackage(pkg.id, form),
    onSuccess: (p) => {
      void qc.invalidateQueries({ queryKey: QUERY_KEY })
      toast.success(`Saved ${p.name} ${p.version}`)
      onClose()
    },
    onError: (e) => setError(errorText(e)),
  })
  const set = (k: keyof typeof form, v: string) => setForm((f) => ({ ...f, [k]: v }))
  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? onClose() : undefined)}
      title={`Edit ${pkg.name} ${pkg.version}`}
      description="Changes apply to new installs; jobs already queued keep their arguments."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={() => save.mutate()} loading={save.isPending}>
            Save
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field label="Name">{(p) => <Input {...p} value={form.name} maxLength={120} onChange={(e) => set('name', e.target.value)} />}</Field>
        <Field label="Version">{(p) => <Input {...p} value={form.version} maxLength={64} onChange={(e) => set('version', e.target.value)} />}</Field>
        <Field label="Silent-install arguments" help={ARGS_HELP}>
          {(p) => <Input {...p} className="font-mono" value={form.install_args} maxLength={500} onChange={(e) => set('install_args', e.target.value)} />}
        </Field>
        <Field label="Skip PCs that already have" help={DETECT_HELP}>
          {(p) => <Input {...p} value={form.detect_name} maxLength={255} onChange={(e) => set('detect_name', e.target.value)} />}
        </Field>
        <Field label="Notes">{(p) => <Input {...p} value={form.notes} maxLength={2000} onChange={(e) => set('notes', e.target.value)} />}</Field>
        <FormError message={error} />
      </div>
    </Dialog>
  )
}

// ---------------------------------------------------------------------------------------------- install

function InstallDialog({ pkg, onClose }: { pkg: SoftwarePackage; onClose: () => void }) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const toast = useToast()
  const [ids, setIds] = useState<number[]>([])
  const [error, setError] = useState<string | null>(null)
  const install = useMutation({
    mutationFn: () => installPackage(pkg.id, ids),
    onSuccess: (job) => {
      void qc.invalidateQueries({ queryKey: ['jobs'] })
      toast.success(`${pkg.name} ${pkg.version} queued on ${job.counts.total} ${job.counts.total === 1 ? 'device' : 'devices'}`)
      onClose()
      navigate(jobPath(job.id))
    },
    onError: (e) => setError(errorText(e)),
  })
  const pick = (next: number[]) => {
    setIds(next)
    if (next.length) setError(null)
  }
  const submit = () => {
    if (ids.length === 0) {
      setError('Pick at least one device')
      return
    }
    setError(null)
    install.mutate()
  }
  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? onClose() : undefined)}
      size="detail"
      title={`Install ${pkg.name} ${pkg.version}`}
      description={`${pkg.kind.toUpperCase()} · ${formatBytes(pkg.size_bytes)} · SHA-256 ${shortSha(pkg.sha256)}`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" icon={<Download />} onClick={submit} loading={install.isPending}>
            {ids.length ? `Install on ${ids.length} ${ids.length === 1 ? 'device' : 'devices'}` : 'Install'}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        {!pkg.file_present ? (
          <Banner kind="warn" title="File missing">
            The installer file is not on the Orbit server, so installs will fail. Upload it again.
          </Banner>
        ) : null}
        <DevicePicker right="software.install" value={ids} onChange={pick} />
        <p className="rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-text">{installSummary(pkg, ids.length)}</p>
        <FormError message={error} />
      </div>
    </Dialog>
  )
}

// ---------------------------------------------------------------------------------------------- page

export function SoftwarePage() {
  const { isSuperAdmin, can } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const q = useQuery({ queryKey: QUERY_KEY, queryFn: listPackages })
  const [uploading, setUploading] = useState(false)
  const [editing, setEditing] = useState<SoftwarePackage | null>(null)
  const [installing, setInstalling] = useState<SoftwarePackage | null>(null)
  const [deleting, setDeleting] = useState<SoftwarePackage | null>(null)
  const items = useMemo(() => q.data?.items ?? [], [q.data])
  const canInstall = can('software.install')

  const toggle = useMutation({
    mutationFn: (p: SoftwarePackage) => updatePackage(p.id, { is_active: !p.is_active }),
    onSuccess: (p) => {
      void qc.invalidateQueries({ queryKey: QUERY_KEY })
      toast.success(p.is_active ? `${p.name} ${p.version} is on again` : `${p.name} ${p.version} is turned off`)
    },
    onError: (e) => toast.error(errorText(e)),
  })
  const remove = useMutation({
    mutationFn: (p: SoftwarePackage) => deletePackage(p.id),
    onSuccess: (_r, p) => {
      void qc.invalidateQueries({ queryKey: QUERY_KEY })
      toast.success(`Deleted ${p.name} ${p.version}`)
      setDeleting(null)
    },
    onError: (e) => {
      toast.error(errorText(e))
      setDeleting(null)
    },
  })

  const columns: Column<SoftwarePackage>[] = [
    {
      key: 'name',
      header: 'Software',
      fill: true,
      className: 'min-w-44',
      sort: (p) => p.name.toLowerCase(),
      cell: (p) => (
        <div className="flex min-w-0 flex-col">
          <span className="flex min-w-0 items-center gap-2">
            <span className="truncate font-medium" title={p.name}>
              {p.name}
            </span>
            {!p.is_active ? <StatusBadge status={{ kind: 'unknown', label: 'Off' }} /> : null}
            {!p.file_present ? <StatusBadge status={{ kind: 'warn', label: 'File missing' }} /> : null}
          </span>
          <span className="truncate text-xs text-subtle" title={p.notes || p.file_name}>
            {p.notes || p.file_name}
          </span>
        </div>
      ),
    },
    { key: 'version', header: 'Version', mono: true, sort: (p) => p.version, cell: (p) => p.version },
    { key: 'kind', header: 'Type', hideBelow: 'sm', cell: (p) => p.kind.toUpperCase() },
    { key: 'size', header: 'Size', align: 'right', hideBelow: 'md', sort: (p) => p.size_bytes, cell: (p) => formatBytes(p.size_bytes) },
    {
      key: 'sha',
      header: 'SHA-256',
      mono: true,
      hideBelow: 'lg',
      cell: (p) => (
        <Tooltip content={p.sha256}>
          <span tabIndex={0}>{shortSha(p.sha256)}</span>
        </Tooltip>
      ),
    },
    {
      key: 'args',
      header: 'Silent-install arguments',
      mono: true,
      hideBelow: 'xl',
      cell: (p) => (
        <span className="block max-w-56 truncate" title={p.install_args}>
          {p.install_args}
        </span>
      ),
    },
    {
      key: 'uploaded',
      header: 'Uploaded',
      hideBelow: 'md',
      sort: (p) => p.created_at,
      cell: (p) => (
        <Tooltip content={absoluteTime(p.created_at)}>
          <span className="text-muted">
            {relativeTime(p.created_at)} by {p.created_by || '—'}
          </span>
        </Tooltip>
      ),
    },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      cell: (p) => (
        <div className="flex items-center justify-end gap-1">
          {canInstall && p.is_active ? (
            <Button size="sm" variant="primary" icon={<Download />} onClick={() => setInstalling(p)} aria-label={`Install ${p.name} ${p.version} on devices`}>
              Install on…
            </Button>
          ) : null}
          {isSuperAdmin ? (
            <>
              <Button size="sm" variant="ghost" onClick={() => setEditing(p)} aria-label={`Edit ${p.name} ${p.version}`}>
                Edit
              </Button>
              <Button size="sm" variant="ghost" onClick={() => toggle.mutate(p)} aria-label={`Turn ${p.name} ${p.version} ${p.is_active ? 'off' : 'on'}`}>
                {p.is_active ? 'Turn off' : 'Turn on'}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setDeleting(p)} aria-label={`Delete ${p.name} ${p.version}`}>
                Delete
              </Button>
            </>
          ) : null}
        </div>
      ),
    },
  ]

  return (
    <div>
      <PageHeader
        title="Software"
        description={
          isSuperAdmin
            ? 'The software library. Upload an installer once; install it silently on many PCs. PCs that are off install it when they come back.'
            : 'Software from the library, kept by the super admins. Installs run silently as SYSTEM.'
        }
        actions={
          <>
            <ExportButton page="software" />
            {isSuperAdmin ? (
              <Button variant="primary" icon={<Upload />} onClick={() => setUploading(true)}>
                Upload installer
              </Button>
            ) : null}
          </>
        }
      />
      <Card>
        {q.isError ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : (
          <DataTable
            caption="Software library"
            rows={q.data?.items}
            columns={columns}
            rowKey={(p) => p.id}
            loading={q.isLoading}
            empty={
              <EmptyState icon={<Package />} title="No software yet">
                {isSuperAdmin ? 'Upload the first installer with "Upload installer".' : 'A super admin uploads installers to the library.'}
              </EmptyState>
            }
          />
        )}
      </Card>

      {uploading ? <UploadDialog existing={items} onClose={() => setUploading(false)} /> : null}
      {editing ? <EditDialog pkg={editing} onClose={() => setEditing(null)} /> : null}
      {installing ? <InstallDialog pkg={installing} onClose={() => setInstalling(null)} /> : null}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(v) => (!v ? setDeleting(null) : undefined)}
        title={`Delete ${deleting ? `${deleting.name} ${deleting.version}` : 'package'}?`}
        body="The installer file is removed from the Orbit server too. Past jobs keep their history. A job that is still installing it must finish (or be cancelled) first."
        confirmLabel="Delete"
        onConfirm={() => deleting && remove.mutate(deleting)}
        loading={remove.isPending}
      />
    </div>
  )
}
