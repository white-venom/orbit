// Control → Jobs: every control action (restart, shutdown, wake, script, install, screenshot) as a job with one row
// per device. The list shows each job's progress; the job page shows each device's result and output, refreshes
// every 3 seconds while the job runs, and can cancel what hasn't started or retry what failed or expired.
import { useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Ban, ChevronLeft, ChevronRight, ListChecks, RotateCcw, SearchX } from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { absoluteTime, relativeTime } from '@/lib/format'
import {
  cancelJob,
  countsText,
  getJob,
  getJobTarget,
  isJobOpen,
  jobFacts,
  jobKindLabel,
  jobPath,
  jobStatusView,
  KIND_FILTERS,
  listJobs,
  outputPreview,
  progressParts,
  retryJob,
  targetStatus,
  type Job,
  type JobCounts,
  type JobDetail,
  type JobStatus,
  type JobTarget,
  type TargetStatus,
} from '@/lib/jobs'
import { deviceLabel } from '@/lib/setup'
import { cn } from '@/lib/utils'
import { PcUserLine } from '@/components/pc-name'
import { Button, ButtonLink } from '@/components/ui/button'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Banner, EmptyState, ErrorState, Freshness, KeyValue, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Checkbox, Field, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { ExportButton } from '@/components/export/export-button'

const PAGE_SIZE = 25
const OPEN_REFRESH_MS = 3000

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : 'Something went wrong'
}

function When({ ts }: { ts: string | null }) {
  if (!ts) return <span className="text-subtle">—</span>
  return (
    <Tooltip content={absoluteTime(ts)}>
      <span className="text-muted">{relativeTime(ts)}</span>
    </Tooltip>
  )
}

/** A thin bar split by result (done, failed, other, waiting, running) plus the counts in words. */
export function JobProgress({ counts, className }: { counts: JobCounts; className?: string }) {
  const parts = progressParts(counts)
  const text = countsText(counts)
  return (
    <div className={cn('flex min-w-36 flex-col gap-1', className)}>
      <div className="flex h-2 w-full overflow-hidden rounded-sm bg-surface-3" role="img" aria-label={`Progress: ${text}`}>
        {parts.map((p) => (
          <span key={p.key} className={p.className} style={{ width: `${p.pct}%` }} />
        ))}
      </div>
      <span className="text-xs text-muted">{text}</span>
    </div>
  )
}

// ---------------------------------------------------------------------------------------------- the list

export function JobsPage() {
  const navigate = useNavigate()
  // Other pages can link here with ?device_id= (jobs of one device) and ?kind=.
  const [params, setParams] = useSearchParams()
  const deviceParam = Number(params.get('device_id'))
  const deviceId = Number.isInteger(deviceParam) && deviceParam > 0 ? deviceParam : undefined
  const [kind, setKind] = useState(() => params.get('kind') ?? '')
  const [status, setStatus] = useState<'' | 'open' | JobStatus>('')
  const [mine, setMine] = useState(false)
  const [page, setPage] = useState(0)
  const query = {
    kind: kind || undefined,
    status: status || undefined,
    created_by: mine ? ('me' as const) : undefined,
    device_id: deviceId,
  }
  const q = useQuery({
    queryKey: ['jobs', query, page],
    queryFn: () => listJobs({ ...query, limit: PAGE_SIZE, offset: page * PAGE_SIZE }),
    placeholderData: keepPreviousData,
    // Quick while something runs, so progress moves; slow otherwise.
    refetchInterval: (qq) => (qq.state.data?.items.some(isJobOpen) ? OPEN_REFRESH_MS : 30_000),
  })
  // The banner names the device ("Front desk (DESKTOP-7GH2K1Q)"); its id only if the device can't be read.
  const device = useQuery({
    queryKey: ['device', deviceId],
    queryFn: () => api.device(deviceId!),
    enabled: deviceId !== undefined,
    staleTime: 60_000,
    retry: false,
  })
  const deviceText = device.data ? deviceLabel(device.data) : device.isLoading ? 'this device' : `device #${deviceId}`
  const total = q.data?.total ?? 0
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const filter = (fn: () => void) => {
    fn()
    setPage(0)
  }

  const columns: Column<Job>[] = [
    {
      key: 'title',
      header: 'Job',
      fill: true,
      className: 'min-w-48',
      cell: (j) => (
        <div className="flex min-w-0 flex-col">
          <Link to={jobPath(j.id)} className="block truncate font-medium text-link hover:underline" title={j.title}>
            {j.title}
          </Link>
          <span className="block truncate text-xs text-subtle">
            {jobKindLabel(j.kind)} · #{j.id}
          </span>
        </div>
      ),
    },
    {
      key: 'devices',
      header: 'Devices',
      hideBelow: 'lg',
      cell: (j) => (
        <span className="block max-w-56 truncate font-mono text-[12.5px]" title={j.devices_label}>
          {j.devices_label || '—'}
        </span>
      ),
    },
    { key: 'progress', header: 'Progress', cell: (j) => <JobProgress counts={j.counts} /> },
    { key: 'status', header: 'Status', cell: (j) => <StatusBadge status={jobStatusView(j)} /> },
    { key: 'by', header: 'Started by', hideBelow: 'md', cell: (j) => <span className="text-muted">{j.created_by || '—'}</span> },
    { key: 'created', header: 'Created', hideBelow: 'sm', cell: (j) => <When ts={j.created_at} /> },
  ]

  return (
    <div>
      <PageHeader
        title="Jobs"
        description="Every control action on PCs: restarts, shutdowns, scripts, installs and screenshots, with the result on each device."
        actions={
          <>
            <Freshness asOf={q.data?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            <ExportButton page="jobs" params={{ kind, status, mine: mine ? 'me' : undefined, device_id: deviceId }} />
          </>
        }
      />
      {deviceId ? (
        <Banner
          kind="info"
          title="One device"
          className="mb-4"
          action={
            <Button
              size="sm"
              onClick={() => {
                const next = new URLSearchParams(params)
                next.delete('device_id')
                setParams(next)
                setPage(0)
              }}
            >
              Show all jobs
            </Button>
          }
        >
          Only jobs that include <span className="font-medium text-text">{deviceText}</span> are shown.
        </Banner>
      ) : null}
      <Card>
        <div className="grid grid-cols-1 gap-3 border-b border-border px-4 py-3 sm:grid-cols-[repeat(2,minmax(0,14rem))_1fr] sm:items-end">
          <Field label="Kind">
            {(p) => (
              <NativeSelect {...p} value={kind} onChange={(e) => filter(() => setKind(e.target.value))}>
                {KIND_FILTERS.map((k) => (
                  <option key={k.value} value={k.value}>
                    {k.label}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
          <Field label="Status">
            {(p) => (
              <NativeSelect {...p} value={status} onChange={(e) => filter(() => setStatus(e.target.value as '' | 'open' | JobStatus))}>
                <option value="">Any status</option>
                <option value="open">Still running or waiting</option>
                <option value="done">Finished</option>
                <option value="cancelled">Cancelled</option>
              </NativeSelect>
            )}
          </Field>
          <div className="sm:pb-1.5">
            <Checkbox checked={mine} onCheckedChange={(v) => filter(() => setMine(v))} label="Only jobs I started" />
          </div>
        </div>
        {q.isError ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : (
          <DataTable
            caption="Control jobs"
            rows={q.data?.items}
            columns={columns}
            rowKey={(j) => j.id}
            loading={q.isLoading}
            rowLinked
            onRowClick={(j) => navigate(jobPath(j.id))}
            pageSize={PAGE_SIZE}
            empty={
              <EmptyState icon={<ListChecks />} title={kind || status || mine || deviceId ? 'No jobs match these filters' : 'No jobs yet'}>
                Jobs appear here when someone restarts or shuts down PCs, runs a script, installs software or takes a
                screenshot.
              </EmptyState>
            }
          />
        )}
        {total > PAGE_SIZE ? (
          <div className="flex items-center justify-between gap-2 border-t border-border px-3 py-2 text-xs text-muted">
            <span>
              {page * PAGE_SIZE + 1}–{Math.min(total, (page + 1) * PAGE_SIZE)} of {total}
            </span>
            <div className="flex gap-1">
              <Button size="icon-sm" variant="ghost" aria-label="Newer jobs" disabled={page === 0} onClick={() => setPage(page - 1)}>
                <ChevronLeft />
              </Button>
              <Button size="icon-sm" variant="ghost" aria-label="Older jobs" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>
                <ChevronRight />
              </Button>
            </div>
          </div>
        ) : null}
      </Card>
    </div>
  )
}

// ---------------------------------------------------------------------------------------------- one job

function OutputDialog({ job, target, onClose }: { job: JobDetail; target: JobTarget; onClose: () => void }) {
  const full = useQuery({
    queryKey: ['job-target', job.id, target.id],
    queryFn: () => getJobTarget(job.id, target.id),
    enabled: target.output_clipped,
  })
  const t = full.data ?? target
  const s = targetStatus[t.status]
  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? onClose() : undefined)}
      size="detail"
      title={`Output from ${t.hostname}`}
      description={`${s.label}${t.exit_code !== null ? ` · exit code ${t.exit_code}` : ''}${t.reason ? ` · ${t.reason}` : ''}`}
      footer={<Button onClick={onClose}>Close</Button>}
    >
      {target.output_clipped && full.isLoading ? <p className="mb-2 text-xs text-subtle">Loading the full output…</p> : null}
      {t.output ? (
        <pre
          tabIndex={0}
          aria-label={`Output from ${t.hostname}`}
          className="max-h-[60vh] overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-surface-2 p-3 font-mono text-xs text-text"
        >
          {t.output}
        </pre>
      ) : (
        <p className="text-sm text-muted">No output from this device.</p>
      )}
    </Dialog>
  )
}

const TARGET_FILTERS: { value: '' | TargetStatus; label: string }[] = [
  { value: '', label: 'All devices' },
  { value: 'failed', label: 'Failed' },
  { value: 'expired', label: 'Expired' },
  { value: 'waiting', label: 'Waiting for PC' },
  { value: 'running', label: 'Running' },
  { value: 'ok', label: 'Done' },
  { value: 'refused', label: 'Refused' },
  { value: 'skipped', label: 'Skipped' },
  { value: 'cancelled', label: 'Cancelled' },
  { value: 'queued', label: 'Queued' },
]

function TargetsCard({ job, onOutput }: { job: JobDetail; onOutput: (t: JobTarget) => void }) {
  const [show, setShow] = useState<'' | TargetStatus>('')
  const rows = show ? job.targets.filter((t) => t.status === show) : job.targets
  const columns: Column<JobTarget>[] = [
    {
      key: 'device',
      header: 'Device',
      sticky: true,
      sort: (t) => t.hostname,
      cell: (t) => (
        <div className="flex flex-col">
          <Link to={`/devices/${t.device_id}`} className="font-mono text-[12.5px] text-link hover:underline">
            {t.hostname}
          </Link>
          <PcUserLine user={t.user_name} />
          <span className="text-xs text-subtle">{t.room_name ? `${t.branch_name} → ${t.room_name}` : (t.branch_name ?? 'No room')}</span>
        </div>
      ),
    },
    {
      key: 'status',
      header: 'Status',
      sort: (t) => t.status,
      cell: (t) => (
        <Tooltip content={targetStatus[t.status].help}>
          <span tabIndex={0} className="inline-flex rounded-sm">
            <StatusBadge status={targetStatus[t.status]} />
          </span>
        </Tooltip>
      ),
    },
    {
      key: 'reason',
      header: 'Reason',
      fill: true,
      className: 'min-w-40',
      cell: (t) =>
        t.reason ? (
          <span className="block truncate text-muted" title={t.reason}>
            {t.reason}
          </span>
        ) : (
          '—'
        ),
    },
    { key: 'exit', header: 'Exit code', align: 'right', mono: true, sort: (t) => t.exit_code, cell: (t) => (t.exit_code === null ? '—' : t.exit_code) },
    { key: 'attempts', header: 'Tries', align: 'right', hideBelow: 'md', sort: (t) => t.attempts, cell: (t) => t.attempts },
    { key: 'started', header: 'Started', hideBelow: 'lg', sort: (t) => t.started_at, cell: (t) => <When ts={t.started_at} /> },
    { key: 'finished', header: 'Finished', hideBelow: 'lg', sort: (t) => t.finished_at, cell: (t) => <When ts={t.finished_at} /> },
    {
      key: 'output',
      header: 'Output',
      cell: (t) => {
        const preview = outputPreview(t.output, 48)
        return preview || t.reason ? (
          <div className="flex items-center gap-2">
            {preview ? <span className="hidden max-w-60 truncate font-mono text-xs text-muted xl:inline">{preview}</span> : null}
            <Button size="sm" variant="ghost" onClick={() => onOutput(t)} aria-label={`Show the output from ${t.hostname}`}>
              Show
            </Button>
          </div>
        ) : (
          '—'
        )
      },
    },
  ]
  return (
    <Card>
      <CardHeader
        title="Devices"
        description={isJobOpen(job) ? 'Updates every 3 seconds while the job runs' : `${job.targets.length} ${job.targets.length === 1 ? 'device' : 'devices'}`}
        actions={
          <div className="w-44">
            <NativeSelect aria-label="Show devices" value={show} onChange={(e) => setShow(e.target.value as '' | TargetStatus)}>
              {TARGET_FILTERS.map((f) => (
                <option key={f.value} value={f.value}>
                  {f.label}
                </option>
              ))}
            </NativeSelect>
          </div>
        }
      />
      <DataTable
        caption="Result on each device"
        rows={rows}
        columns={columns}
        rowKey={(t) => t.id}
        empty={<EmptyState title="No devices with this status" />}
      />
    </Card>
  )
}

export function JobDetailPage() {
  const { id } = useParams()
  const jobId = Number(id)
  const navigate = useNavigate()
  const qc = useQueryClient()
  const toast = useToast()
  const [confirmCancel, setConfirmCancel] = useState(false)
  const [output, setOutput] = useState<JobTarget | null>(null)
  const q = useQuery({
    queryKey: ['job', jobId],
    queryFn: () => getJob(jobId),
    enabled: Number.isInteger(jobId) && jobId > 0,
    refetchInterval: (qq) => (qq.state.data && isJobOpen(qq.state.data) ? OPEN_REFRESH_MS : false),
  })
  const job = q.data

  const cancel = useMutation({
    mutationFn: () => cancelJob(jobId),
    onSuccess: (j) => {
      qc.setQueryData(['job', jobId], j)
      void qc.invalidateQueries({ queryKey: ['jobs'] })
      setConfirmCancel(false)
      toast.success(`Cancelled: ${j.counts.cancelled} ${j.counts.cancelled === 1 ? 'device' : 'devices'} will not run it`)
    },
    onError: (e) => {
      setConfirmCancel(false)
      toast.error(errorText(e))
    },
  })
  const retry = useMutation({
    mutationFn: (which: 'failed' | 'expired') => retryJob(jobId, which),
    onSuccess: (j) => {
      void qc.invalidateQueries({ queryKey: ['jobs'] })
      toast.success(`Retry started on ${j.counts.total} ${j.counts.total === 1 ? 'device' : 'devices'}`)
      navigate(jobPath(j.id))
    },
    onError: (e) => toast.error(errorText(e)),
  })

  if (!Number.isInteger(jobId) || jobId <= 0 || (q.isError && q.error instanceof ApiError && q.error.status === 404))
    return (
      <EmptyState
        icon={<SearchX />}
        title="Job not found"
        action={
          <ButtonLink to="/control/jobs" icon={<ArrowLeft />}>
            All jobs
          </ButtonLink>
        }
      >
        It may have been for devices outside the branches and rooms you can see.
      </EmptyState>
    )
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />
  if (!job)
    return (
      <div className="flex flex-col gap-3">
        <Skeleton className="h-7 w-72" />
        <Skeleton className="h-4 w-96" />
        <Skeleton className="mt-4 h-40 w-full" />
      </div>
    )

  const c = job.counts
  const body = job.kind === 'script.run' && typeof job.params.body === 'string' ? job.params.body : null
  const facts = jobFacts(job)
  const retryable = job.can_retry
  return (
    <div className="flex flex-col gap-4">
      <div>
        <ButtonLink to="/control/jobs" variant="ghost" size="sm" icon={<ArrowLeft />} className="-ml-2 mb-2">
          All jobs
        </ButtonLink>
        <PageHeader
          title={job.title}
          description={`${jobKindLabel(job.kind)} · job #${job.id} · started by ${job.created_by || 'Orbit'} ${relativeTime(job.created_at)}`}
          actions={
            <>
              <Freshness asOf={q.dataUpdatedAt ? new Date(q.dataUpdatedAt).toISOString() : null} />
              <ExportButton page="job" params={{ id: job.id }} />
              {job.can_cancel ? (
                <Button variant="danger" icon={<Ban />} onClick={() => setConfirmCancel(true)}>
                  Cancel job
                </Button>
              ) : null}
              {retryable && c.failed > 0 ? (
                <Button icon={<RotateCcw />} loading={retry.isPending && retry.variables === 'failed'} onClick={() => retry.mutate('failed')}>
                  Retry failed ({c.failed})
                </Button>
              ) : null}
              {retryable && c.expired > 0 ? (
                <Button icon={<RotateCcw />} loading={retry.isPending && retry.variables === 'expired'} onClick={() => retry.mutate('expired')}>
                  Retry expired ({c.expired})
                </Button>
              ) : null}
            </>
          }
        />
      </div>

      <Card>
        <CardHeader title="Summary" actions={<StatusBadge status={jobStatusView(job)} />} />
        <CardBody className="flex flex-col gap-4">
          <JobProgress counts={c} className="max-w-xl" />
          <KeyValue
            items={[
              ['Kind', jobKindLabel(job.kind)],
              ['Started by', job.created_by || 'Orbit'],
              ['Created', absoluteTime(job.created_at)],
              ['Finished', job.finished_at ? absoluteTime(job.finished_at) : isJobOpen(job) ? 'Not yet' : '—'],
              ...(isJobOpen(job) && job.expires_at
                ? ([['PCs that are off wait until', absoluteTime(job.expires_at)]] as [string, string][])
                : []),
              ...(job.forced ? ([['Safety rules', 'Overridden by a super admin']] as [string, string][]) : []),
              ...facts.map(([k, v]) => [k, v, k === 'SHA-256'] as [string, string, boolean]),
            ]}
          />
          {body !== null ? (
            <details className="group rounded-md border border-border">
              <summary className="cursor-pointer select-none px-3 py-2 text-sm font-medium text-text">The script that ran</summary>
              <pre
                tabIndex={0}
                aria-label="The script that ran"
                className="max-h-80 overflow-auto whitespace-pre-wrap break-words border-t border-border bg-surface-2 p-3 font-mono text-xs text-text"
              >
                {body}
              </pre>
            </details>
          ) : null}
        </CardBody>
      </Card>

      <TargetsCard job={job} onOutput={setOutput} />

      <ConfirmDialog
        open={confirmCancel}
        onOpenChange={setConfirmCancel}
        title={`Cancel job #${job.id}?`}
        body={`Devices that haven't started (${c.queued + c.waiting}) won't run "${job.title}". Devices already running it finish on their own.`}
        confirmLabel="Cancel job"
        onConfirm={() => cancel.mutate()}
        loading={cancel.isPending}
      />
      {output ? <OutputDialog job={job} target={output} onClose={() => setOutput(null)} /> : null}
    </div>
  )
}
