// Control → Scripts (req 28): the script library. Super admins write and change the scripts (every change is a new
// version with a new SHA-256); staff with "Run scripts" read them and run them on the devices they manage. A run
// becomes a job (Control → Jobs) with the output of every PC.
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Play, Plus, ShieldAlert, SquareTerminal } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { absoluteTime, relativeTime } from '@/lib/format'
import { jobPath } from '@/lib/jobs'
import {
  createScript,
  deleteScript,
  EMPTY_SCRIPT,
  formatTimeout,
  listScripts,
  MAX_TIMEOUT,
  MIN_TIMEOUT,
  runAsText,
  runScript,
  runSummary,
  scriptOs,
  shellLabel,
  shortSha,
  updateScript,
  validateScript,
  type RunAs,
  type Script,
  type ScriptInput,
  type ScriptShell,
} from '@/lib/scripts'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Banner, EmptyState, ErrorState, KeyValue, PageHeader } from '@/components/ui/feedback'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { DevicePicker } from '@/components/device-picker'
import { ExportButton } from '@/components/export/export-button'

const QUERY_KEY = ['scripts']
const textareaCls =
  'min-h-64 w-full resize-y rounded-md border border-border-strong bg-surface px-2.5 py-2 font-mono text-xs leading-5 text-text transition-colors duration-[120ms] hover:border-muted focus-visible:border-ring dark:bg-surface-2 aria-[invalid=true]:border-crit-dot'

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

// ---------------------------------------------------------------------------------------------- editor

function ScriptEditor({ script, onClose }: { script: Script | null; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [form, setForm] = useState<ScriptInput>(
    script
      ? {
          name: script.name,
          description: script.description,
          shell: script.shell,
          body: script.body,
          run_as: script.run_as,
          timeout_seconds: script.timeout_seconds,
        }
      : EMPTY_SCRIPT,
  )
  const [errors, setErrors] = useState<Partial<Record<keyof ScriptInput, string>>>({})
  const [error, setError] = useState<string | null>(null)
  const set = <K extends keyof ScriptInput>(k: K, v: ScriptInput[K]) => setForm((f) => ({ ...f, [k]: v }))

  const save = useMutation({
    mutationFn: () => (script ? updateScript(script.id, form) : createScript(form)),
    onSuccess: (s) => {
      void qc.invalidateQueries({ queryKey: QUERY_KEY })
      toast.success(script ? `Saved ${s.name} as version ${s.version}` : `Added ${s.name} to the library`)
      onClose()
    },
    onError: (e) => setError(errorText(e)),
  })
  const submit = () => {
    const e = validateScript(form)
    setErrors(e)
    setError(null)
    if (Object.keys(e).length === 0) save.mutate()
  }

  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? onClose() : undefined)}
      size="detail"
      title={script ? `Edit ${script.name}` : 'New script'}
      description={
        script
          ? `Version ${script.version}. Saving a change makes version ${script.version + 1}; jobs already queued keep the version they started with.`
          : 'Scripts run on PCs through MeshCentral: PowerShell and cmd on Windows, bash on Linux. Test a new script on one PC first.'
      }
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={submit} loading={save.isPending}>
            {script ? 'Save' : 'Add script'}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field label="Name" error={errors.name}>
          {(p) => <Input {...p} value={form.name} maxLength={120} onChange={(e) => set('name', e.target.value)} />}
        </Field>
        <Field label="What it does" help="One or two sentences for the people who run it.">
          {(p) => <Input {...p} value={form.description} maxLength={2000} onChange={(e) => set('description', e.target.value)} />}
        </Field>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <Field label="Shell">
            {(p) => (
              <NativeSelect {...p} value={form.shell} onChange={(e) => set('shell', e.target.value as ScriptShell)}>
                <option value="powershell">{shellLabel.powershell}</option>
                <option value="cmd">{shellLabel.cmd}</option>
                <option value="bash">{shellLabel.bash}</option>
              </NativeSelect>
            )}
          </Field>
          <Field label="Runs as">
            {(p) => (
              <NativeSelect {...p} value={form.run_as} onChange={(e) => set('run_as', e.target.value as RunAs)}>
                <option value="system">{form.shell === 'bash' ? 'root (full rights)' : 'SYSTEM (full rights)'}</option>
                <option value="user">The logged-in user</option>
              </NativeSelect>
            )}
          </Field>
          <Field label="Stop after (seconds)" error={errors.timeout_seconds} help={`${MIN_TIMEOUT} to ${MAX_TIMEOUT}`}>
            {(p) => (
              <Input
                {...p}
                type="number"
                min={MIN_TIMEOUT}
                max={MAX_TIMEOUT}
                value={Number.isNaN(form.timeout_seconds) ? '' : form.timeout_seconds}
                onChange={(e) => set('timeout_seconds', e.target.valueAsNumber)}
              />
            )}
          </Field>
        </div>
        <Field label="Script" error={errors.body} help="Plain text. It runs exactly as written; the output comes back to the job page.">
          {(p) => (
            <textarea
              {...p}
              className={textareaCls}
              spellCheck={false}
              autoCapitalize="off"
              autoCorrect="off"
              value={form.body}
              onChange={(e) => set('body', e.target.value)}
            />
          )}
        </Field>
        <FormError message={error} />
      </div>
    </Dialog>
  )
}

function ScriptViewer({ script, onClose, onRun }: { script: Script; onClose: () => void; onRun?: () => void }) {
  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? onClose() : undefined)}
      size="detail"
      title={script.name}
      description={script.description || undefined}
      footer={
        <>
          <Button onClick={onClose}>Close</Button>
          {onRun ? (
            <Button variant="primary" icon={<Play />} onClick={onRun}>
              Run on…
            </Button>
          ) : null}
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <KeyValue
          items={[
            ['Version', `${script.version} (changed ${absoluteTime(script.updated_at)} by ${script.updated_by || script.created_by})`],
            ['SHA-256', script.sha256, true],
            ['Runs as', runAsText(script)],
            ['Shell', shellLabel[script.shell]],
            ['Stops after', formatTimeout(script.timeout_seconds)],
          ]}
        />
        <pre
          tabIndex={0}
          aria-label={`The script ${script.name}`}
          className="max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-surface-2 p-3 font-mono text-xs text-text"
        >
          {script.body}
        </pre>
      </div>
    </Dialog>
  )
}

// ---------------------------------------------------------------------------------------------- run

function RunDialog({ script, onClose }: { script: Script; onClose: () => void }) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const toast = useToast()
  const [ids, setIds] = useState<number[]>([])
  const [error, setError] = useState<string | null>(null)
  const run = useMutation({
    mutationFn: () => runScript(script.id, ids),
    onSuccess: (job) => {
      void qc.invalidateQueries({ queryKey: ['jobs'] })
      toast.success(`${script.name} queued on ${job.counts.total} ${job.counts.total === 1 ? 'device' : 'devices'}`)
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
    run.mutate()
  }
  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? onClose() : undefined)}
      size="detail"
      title={`Run ${script.name}`}
      description={`Version ${script.version} · SHA-256 ${shortSha(script.sha256)}`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" icon={<Play />} onClick={submit} loading={run.isPending}>
            {ids.length ? `Run on ${ids.length} ${ids.length === 1 ? 'device' : 'devices'}` : 'Run'}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        {script.run_as === 'system' ? (
          <Banner kind="warn" icon={<ShieldAlert />} title={`Runs as ${runAsText(script)}`}>
            The script has full rights on every PC you pick. Read it first if you are not sure what it does.
          </Banner>
        ) : null}
        <p className="text-sm text-muted">
          {script.shell === 'bash'
            ? 'A bash script runs on Linux devices, so only those are listed.'
            : `A ${shellLabel[script.shell]} script runs on Windows devices, so Linux devices are not listed.`}
        </p>
        <DevicePicker right="scripts.run" value={ids} onChange={pick} os={scriptOs(script.shell)} />
        <p className="rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-text">{runSummary(script, ids.length)}</p>
        <FormError message={error} />
      </div>
    </Dialog>
  )
}

// ---------------------------------------------------------------------------------------------- page

export function ScriptsPage() {
  const { isSuperAdmin, can } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const q = useQuery({ queryKey: QUERY_KEY, queryFn: listScripts })
  const [editing, setEditing] = useState<Script | 'new' | null>(null)
  const [viewing, setViewing] = useState<Script | null>(null)
  const [running, setRunning] = useState<Script | null>(null)
  const [deleting, setDeleting] = useState<Script | null>(null)
  const canRun = can('scripts.run')

  const remove = useMutation({
    mutationFn: (s: Script) => deleteScript(s.id),
    onSuccess: (r, s) => {
      void qc.invalidateQueries({ queryKey: QUERY_KEY })
      toast.success(r.deleted ? `Deleted ${s.name}` : `${s.name} was used by jobs, so it was turned off instead`)
      setDeleting(null)
    },
    onError: (e) => {
      toast.error(errorText(e))
      setDeleting(null)
    },
  })
  const turnOn = useMutation({
    mutationFn: (s: Script) => updateScript(s.id, { is_active: true }),
    onSuccess: (s) => {
      void qc.invalidateQueries({ queryKey: QUERY_KEY })
      toast.success(`${s.name} is on again`)
    },
    onError: (e) => toast.error(errorText(e)),
  })

  const columns: Column<Script>[] = [
    {
      key: 'name',
      header: 'Script',
      fill: true,
      className: 'min-w-48',
      sort: (s) => s.name.toLowerCase(),
      cell: (s) => (
        <div className="flex min-w-0 flex-col">
          <span className="flex min-w-0 items-center gap-2">
            <span className="truncate font-medium" title={s.name}>
              {s.name}
            </span>
            {!s.is_active ? <StatusBadge status={{ kind: 'unknown', label: 'Off' }} /> : null}
          </span>
          {s.description ? (
            <span className="truncate text-xs text-subtle" title={s.description}>
              {s.description}
            </span>
          ) : null}
        </div>
      ),
    },
    { key: 'shell', header: 'Shell', hideBelow: 'md', cell: (s) => shellLabel[s.shell] },
    { key: 'run_as', header: 'Runs as', cell: (s) => runAsText(s) },
    { key: 'timeout', header: 'Stops after', hideBelow: 'lg', align: 'right', cell: (s) => formatTimeout(s.timeout_seconds) },
    { key: 'version', header: 'Version', align: 'right', sort: (s) => s.version, cell: (s) => s.version },
    {
      key: 'sha',
      header: 'SHA-256',
      hideBelow: 'lg',
      mono: true,
      cell: (s) => (
        <Tooltip content={s.sha256}>
          <span tabIndex={0}>{shortSha(s.sha256)}</span>
        </Tooltip>
      ),
    },
    {
      key: 'updated',
      header: 'Changed',
      hideBelow: 'md',
      sort: (s) => s.updated_at,
      cell: (s) => (
        <Tooltip content={`${absoluteTime(s.updated_at)} by ${s.updated_by || s.created_by}`}>
          <span className="text-muted">{relativeTime(s.updated_at)}</span>
        </Tooltip>
      ),
    },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      cell: (s) => (
        <div className="flex items-center justify-end gap-1">
          {canRun && s.is_active ? (
            <Button size="sm" variant="primary" icon={<Play />} onClick={() => setRunning(s)} aria-label={`Run ${s.name} on devices`}>
              Run on…
            </Button>
          ) : null}
          {isSuperAdmin ? (
            <>
              <Button size="sm" variant="ghost" onClick={() => setEditing(s)} aria-label={`Edit ${s.name}`}>
                Edit
              </Button>
              {s.is_active ? (
                <Button size="sm" variant="ghost" onClick={() => setDeleting(s)} aria-label={`Delete ${s.name}`}>
                  Delete
                </Button>
              ) : (
                <Button size="sm" variant="ghost" onClick={() => turnOn.mutate(s)} aria-label={`Turn ${s.name} on`}>
                  Turn on
                </Button>
              )}
            </>
          ) : (
            <Button size="sm" variant="ghost" onClick={() => setViewing(s)} aria-label={`View ${s.name}`}>
              View
            </Button>
          )}
        </div>
      ),
    },
  ]

  return (
    <div>
      <PageHeader
        title="Scripts"
        description={
          isSuperAdmin
            ? 'The script library. Scripts run on PCs through MeshCentral; staff with "Run scripts" can run them but not change them.'
            : 'Scripts from the library, kept by the super admins. Open one to read it before you run it.'
        }
        actions={
          <>
            <ExportButton page="scripts" />
            {isSuperAdmin ? (
              <Button variant="primary" icon={<Plus />} onClick={() => setEditing('new')}>
                New script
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
            caption="Script library"
            rows={q.data?.items}
            columns={columns}
            rowKey={(s) => s.id}
            loading={q.isLoading}
            empty={
              <EmptyState icon={<SquareTerminal />} title="No scripts yet">
                {isSuperAdmin ? 'Add the first script with "New script".' : 'A super admin adds scripts to the library.'}
              </EmptyState>
            }
          />
        )}
      </Card>

      {editing ? <ScriptEditor script={editing === 'new' ? null : editing} onClose={() => setEditing(null)} /> : null}
      {viewing ? (
        <ScriptViewer
          script={viewing}
          onClose={() => setViewing(null)}
          onRun={
            canRun && viewing.is_active
              ? () => {
                  setRunning(viewing)
                  setViewing(null)
                }
              : undefined
          }
        />
      ) : null}
      {running ? <RunDialog script={running} onClose={() => setRunning(null)} /> : null}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(v) => (!v ? setDeleting(null) : undefined)}
        title={`Delete ${deleting?.name ?? 'script'}?`}
        body="If a job used this script, it is turned off instead, so the job history keeps it. Jobs already queued still run."
        confirmLabel="Delete"
        onConfirm={() => deleting && remove.mutate(deleting)}
        loading={remove.isPending}
      />
    </div>
  )
}
