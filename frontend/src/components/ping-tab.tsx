// The Ping tab of the device page: ping, port check and trace route, from the Orbit server or from the PC itself.
// Polls the job once a second (backend: app/ping.py, routers/ping.py). Keeps at most MAX_KEPT replies in the page.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Activity, Copy, Download, Play, Square } from 'lucide-react'
import { apiGet, apiPost } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import type { DeviceDetail } from '@/lib/types'
import {
  TRACE_NOTE,
  DEFAULT_FORM,
  LIMITS,
  PORT_PRESETS,
  buildRequest,
  formError,
  formatMs,
  sparkPoints,
  statusLabel,
  toCsv,
  toText,
  verdict,
  type PingForm,
  type PingJob,
  type PingReply,
  type PingSummary,
} from '@/lib/ping'
import { Button } from '@/components/ui/button'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { Banner } from '@/components/ui/feedback'

const MAX_KEPT = 1500
const SHOWN_ROWS = 200
const OTHER_PORT = 'other'

export function PingTab({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const canPc = can('remote.control') && d.os_family !== 'linux'
  const ipList = useMemo(() => d.ips.filter((i) => !!i.ip), [d.ips])
  const [form, setForm] = useState<PingForm>({ ...DEFAULT_FORM, ips: ipList.map((i) => i.ip) })
  const [portChoice, setPortChoice] = useState('3389')
  const [job, setJob] = useState<PingJob | null>(null)
  const [replies, setReplies] = useState<PingReply[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const lastSeq = useRef(0)
  const set = (patch: Partial<PingForm>) => setForm((f) => ({ ...f, ...patch }))
  const problem = formError(form)
  const running = job?.state === 'running'

  const take = useCallback((j: PingJob) => {
    lastSeq.current = Math.max(lastSeq.current, j.next_seq)
    if (j.replies.length) setReplies((old) => [...old, ...j.replies].slice(-MAX_KEPT))
    setJob(j)
  }, [])

  // Poll once a second while the job runs.
  const jobId = job?.id
  useEffect(() => {
    if (!jobId || !running) return
    let dead = false
    const timer = window.setInterval(() => {
      apiGet<PingJob>(`/ping/jobs/${jobId}`, { after: lastSeq.current })
        .then((j) => !dead && take(j))
        .catch((e: unknown) => {
          if (dead) return
          setError(e instanceof Error ? e.message : 'Lost contact with the server')
          setJob((old) => (old ? { ...old, state: 'error' } : old))
        })
    }, 1000)
    return () => {
      dead = true
      window.clearInterval(timer)
    }
  }, [jobId, running, take])

  // Leaving the tab stops a non-stop ping.
  const stopRef = useRef<() => void>(() => undefined)
  useEffect(() => {
    stopRef.current = () => {
      if (jobId && running) void apiPost(`/ping/jobs/${jobId}/stop`).catch(() => undefined)
    }
  }, [jobId, running])
  useEffect(() => () => stopRef.current(), [])

  async function start() {
    setError(null)
    setBusy(true)
    try {
      lastSeq.current = 0
      setReplies([])
      setJob(null)
      const j = await apiPost<PingJob>(`/devices/${d.id}/ping`, buildRequest(form))
      take(j)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not start')
    } finally {
      setBusy(false)
    }
  }

  async function stop() {
    if (!job) return
    try {
      take(await apiPost<PingJob>(`/ping/jobs/${job.id}/stop`))
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not stop')
    }
  }

  function download() {
    const blob = new Blob([toCsv(replies, job?.kind ?? form.kind)], { type: 'text/csv' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `ping-${d.hostname}.csv`
    a.click()
    URL.revokeObjectURL(url)
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(toText(replies, job?.kind ?? form.kind))
      setNote('Copied')
    } catch {
      setNote('Could not copy. Use Download instead.')
    }
    window.setTimeout(() => setNote(''), 3000)
  }

  const allTicked = ipList.length > 0 && ipList.every((i) => form.ips.includes(i.ip))
  const kind = job?.kind ?? form.kind

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader title="Ping" description="Check if this PC answers, from the Orbit server or from the PC itself." />
        <CardBody>
          <form
            className="flex flex-col gap-4"
            onSubmit={(e) => {
              e.preventDefault()
              if (!problem && !running && !busy) void start()
            }}
          >
            {form.source === 'server' ? <p className="text-xs text-subtle">{TRACE_NOTE}</p> : null}
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              <Field label="From">
                {(p) => (
                  <NativeSelect
                    {...p}
                    value={form.source}
                    onChange={(e) => {
                      const source = e.target.value as PingForm['source']
                      set({ source, kind: source === 'server' && form.kind === 'trace' ? 'ping' : form.kind })
                    }}
                  >
                    <option value="server">Orbit server</option>
                    <option value="pc" disabled={!canPc}>
                      This PC{canPc ? '' : ' (not available)'}
                    </option>
                  </NativeSelect>
                )}
              </Field>
              <Field label="What to do">
                {(p) => (
                  <NativeSelect {...p} value={form.kind} onChange={(e) => set({ kind: e.target.value as PingForm['kind'] })}>
                    <option value="ping">Ping</option>
                    <option value="port">Port check</option>
                    {form.source === 'pc' ? <option value="trace">Trace route</option> : null}
                  </NativeSelect>
                )}
              </Field>
              {form.kind === 'port' ? (
                <Field label="Port">
                  {(p) => (
                    <div className="flex gap-2">
                      <NativeSelect
                        {...p}
                        value={portChoice}
                        onChange={(e) => {
                          setPortChoice(e.target.value)
                          if (e.target.value !== OTHER_PORT) set({ port: e.target.value })
                        }}
                      >
                        {PORT_PRESETS.map((x) => (
                          <option key={x.port} value={String(x.port)}>
                            {x.label}
                          </option>
                        ))}
                        <option value={OTHER_PORT}>Other port…</option>
                      </NativeSelect>
                      {portChoice === OTHER_PORT ? (
                        <Input
                          aria-label="Port number"
                          inputMode="numeric"
                          className="w-24"
                          value={form.port}
                          onChange={(e) => set({ port: e.target.value })}
                        />
                      ) : null}
                    </div>
                  )}
                </Field>
              ) : null}
            </div>

            <fieldset className="flex flex-col gap-2">
              <legend className="mb-1 text-sm font-medium text-text">Addresses</legend>
              {ipList.length === 0 ? <p className="text-sm text-subtle">This PC has no known address yet. Type one below.</p> : null}
              {ipList.length > 1 ? (
                <Checkbox
                  checked={allTicked}
                  onCheckedChange={(v) => set({ ips: v ? ipList.map((i) => i.ip) : [] })}
                  label="All of this PC's addresses"
                />
              ) : null}
              {ipList.map((i) => (
                <Checkbox
                  key={`${i.interface}-${i.ip}`}
                  checked={form.ips.includes(i.ip)}
                  onCheckedChange={(v) => set({ ips: v ? [...form.ips, i.ip] : form.ips.filter((x) => x !== i.ip) })}
                  label={i.ip}
                  description={i.interface}
                />
              ))}
              <Field
                label="Other address"
                help="An IP address or a name, for example the gateway. Separate several with a space. Only office addresses (192.168.x.x, 10.x.x.x, 172.16-31.x.x) unless you are a super admin."
                className="max-w-xl"
              >
                {(p) => <Input {...p} value={form.extra} onChange={(e) => set({ extra: e.target.value })} placeholder="192.168.1.1" />}
              </Field>
            </fieldset>

            {form.kind !== 'trace' ? (
              <div className="flex flex-wrap items-end gap-4">
                <Field label="How many" className="w-28">
                  {(p) => (
                    <Input
                      {...p}
                      type="number"
                      min={LIMITS.count[0]}
                      max={LIMITS.count[1]}
                      disabled={form.nonStop}
                      value={form.count}
                      onChange={(e) => set({ count: e.target.value })}
                    />
                  )}
                </Field>
                <div className="pb-1.5">
                  <Checkbox
                    checked={form.nonStop}
                    onCheckedChange={(v) => set({ nonStop: v })}
                    label="Non-stop"
                    description="Until you press Stop (30 minutes at most)"
                  />
                </div>
              </div>
            ) : null}

            <details className="group">
              <summary className="cursor-pointer text-sm font-medium text-muted hover:text-text">More options</summary>
              <div className="mt-3 grid gap-4 sm:grid-cols-3">
                {form.kind !== 'trace' ? (
                  <Field label="Wait between tries (seconds)" help="0.2 to 10">
                    {(p) => <Input {...p} type="number" step="0.1" value={form.interval} onChange={(e) => set({ interval: e.target.value })} />}
                  </Field>
                ) : null}
                <Field label="Wait for an answer (seconds)" help="0.5 to 10">
                  {(p) => <Input {...p} type="number" step="0.5" value={form.timeout} onChange={(e) => set({ timeout: e.target.value })} />}
                </Field>
                {form.kind === 'ping' ? (
                  <Field label="Packet size (bytes)" help="32 to 1472">
                    {(p) => <Input {...p} type="number" value={form.size} onChange={(e) => set({ size: e.target.value })} />}
                  </Field>
                ) : null}
              </div>
            </details>

            <p className="flex items-start gap-1.5 text-xs text-subtle">
              <Activity className="mt-0.5 size-3.5 shrink-0" aria-hidden />
              Many PCs block ping. Use Port check (for example RDP 3389) to see if the PC answers.
            </p>

            {problem ? <p className="text-sm text-muted">{problem}</p> : null}
            {error ? <Banner kind="crit" title="Ping did not start">{error}</Banner> : null}

            <div className="flex flex-wrap items-center gap-2">
              <Button type="submit" variant="primary" icon={<Play />} loading={busy} disabled={!!problem || running}>
                Start
              </Button>
              <Button type="button" icon={<Square />} onClick={() => void stop()} disabled={!running}>
                Stop
              </Button>
            </div>
          </form>
        </CardBody>
      </Card>

      {job ? (
        <Results job={job} replies={replies} kind={kind} onCopy={() => void copy()} onDownload={download} note={note} />
      ) : null}
    </div>
  )
}

function stateText(j: PingJob): string {
  if (j.state === 'running') return 'Running…'
  if (j.state === 'stopped') return 'Stopped'
  if (j.state === 'error') return 'Failed'
  return 'Finished'
}

function Results({
  job,
  replies,
  kind,
  onCopy,
  onDownload,
  note,
}: {
  job: PingJob
  replies: PingReply[]
  kind: PingJob['kind']
  onCopy: () => void
  onDownload: () => void
  note: string
}) {
  if (kind === 'trace') return <Trace job={job} />
  const rows = [...replies].reverse().slice(0, SHOWN_ROWS)
  return (
    <Card>
      <CardHeader
        title={`Results: ${stateText(job)}`}
        description={job.source === 'pc' ? 'Pinged from this PC' : 'Pinged from the Orbit server'}
        actions={
          <>
            <Button size="sm" icon={<Copy />} onClick={onCopy} disabled={replies.length === 0}>
              Copy
            </Button>
            <Button size="sm" icon={<Download />} onClick={onDownload} disabled={replies.length === 0}>
              Download CSV
            </Button>
          </>
        }
      />
      <CardBody>
        {job.error ? <Banner kind="crit" title="Ping stopped">{job.error}</Banner> : null}
        <span className="sr-only" role="status">
          {note}
        </span>
        <div className="flex flex-col gap-5" aria-live="polite" aria-atomic="false">
          {job.targets.map((t) => (
            <TargetSummary key={t} target={t} s={job.summary[t]} kind={kind} replies={replies.filter((r) => r.target === t)} />
          ))}
        </div>
        {note ? <p className="mt-2 text-xs text-subtle">{note}</p> : null}
        <div className="mt-4 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Replies, newest first</caption>
            <thead>
              <tr className="border-b border-border text-xs text-subtle">
                <th scope="col" className="py-1.5 pr-3 font-medium">#</th>
                <th scope="col" className="py-1.5 pr-3 font-medium">Address</th>
                <th scope="col" className="py-1.5 pr-3 font-medium">Time (ms)</th>
                <th scope="col" className="py-1.5 pr-3 font-medium">TTL</th>
                <th scope="col" className="py-1.5 font-medium">Result</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.seq} className="border-b border-border/60">
                  <td className="py-1 pr-3 tabular-nums text-subtle">{r.seq}</td>
                  <td className="py-1 pr-3 tabular-nums">{r.target}</td>
                  <td className="py-1 pr-3 tabular-nums">{formatMs(r.ms)}</td>
                  <td className="py-1 pr-3 tabular-nums">{r.ttl ?? '–'}</td>
                  <td className={r.status === 'ok' || r.status === 'open' ? 'py-1 text-ok' : 'py-1 text-crit'}>{statusLabel(r, kind)}</td>
                </tr>
              ))}
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={5} className="py-3 text-subtle">
                    Waiting for the first answer…
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
          {replies.length > SHOWN_ROWS ? (
            <p className="mt-2 text-xs text-subtle">Showing the newest {SHOWN_ROWS}. Download CSV has them all.</p>
          ) : null}
        </div>
      </CardBody>
    </Card>
  )
}

function Tile({ label, value, unit }: { label: string; value: string; unit?: string }) {
  return (
    <div className="rounded-md border border-border px-3 py-2">
      <div className="text-xs text-subtle">{label}</div>
      <div className="text-lg font-semibold tabular-nums text-text">
        {value}
        {unit ? <span className="ml-0.5 text-xs font-normal text-subtle">{unit}</span> : null}
      </div>
    </div>
  )
}

function TargetSummary({ target, s, kind, replies }: { target: string; s: PingSummary | undefined; kind: PingJob['kind']; replies: PingReply[] }) {
  const sum: PingSummary = s ?? { sent: 0, received: 0, loss_pct: 0, min_ms: null, avg_ms: null, max_ms: null, jitter_ms: null, last_error: null }
  const v = verdict(sum, kind)
  const tone = { ok: 'text-ok', warn: 'text-warn', crit: 'text-crit', idle: 'text-subtle' }[v.tone]
  const last = replies.slice(-60).map((r) => (r.ms !== null && (r.status === 'ok' || r.status === 'open') ? r.ms : null))
  const { path, gaps } = sparkPoints(last, 300, 40)
  return (
    <section aria-label={`Summary for ${target}`}>
      <h3 className="text-sm font-medium text-text">
        {target} <span className={`ml-2 text-xs font-normal ${tone}`}>{v.text}</span>
      </h3>
      <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
        <Tile label="Sent" value={String(sum.sent)} />
        <Tile label="Received" value={String(sum.received)} />
        <Tile label="Lost" value={`${sum.loss_pct}`} unit="%" />
        <Tile label="Fastest" value={formatMs(sum.min_ms)} unit="ms" />
        <Tile label="Average" value={formatMs(sum.avg_ms)} unit="ms" />
        <Tile label="Slowest" value={formatMs(sum.max_ms)} unit="ms" />
        <Tile label="Jitter" value={formatMs(sum.jitter_ms)} unit="ms" />
      </div>
      {path ? (
        <svg viewBox="0 0 300 40" className="mt-2 h-10 w-full max-w-md text-primary" role="img" aria-label={`Recent times for ${target}`} preserveAspectRatio="none">
          <path d={path} fill="none" stroke="currentColor" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
          {gaps.map((x, i) => (
            <line key={i} x1={x} x2={x} y1="0" y2="40" className="text-crit" stroke="currentColor" strokeWidth="1" vectorEffect="non-scaling-stroke" />
          ))}
        </svg>
      ) : null}
      {sum.last_error && sum.received < sum.sent ? <p className="mt-1 text-xs text-subtle">Last problem: {sum.last_error}</p> : null}
    </section>
  )
}

function Trace({ job }: { job: PingJob }) {
  return (
    <Card>
      <CardHeader title={`Trace route: ${stateText(job)}`} description={`From this PC to ${job.targets[0]}`} />
      <CardBody>
        {job.error ? <Banner kind="crit" title="Ping stopped">{job.error}</Banner> : null}
        <div role="status" aria-live="polite" className="overflow-x-auto">
          {job.state === 'running' && job.hops.length === 0 ? <p className="text-sm text-subtle">Tracing… this takes up to a minute.</p> : null}
          {job.hops.length ? (
            <table className="w-full text-left text-sm">
              <caption className="sr-only">Hops from this PC</caption>
              <thead>
                <tr className="border-b border-border text-xs text-subtle">
                  <th scope="col" className="py-1.5 pr-3 font-medium">Step</th>
                  <th scope="col" className="py-1.5 pr-3 font-medium">Address</th>
                  <th scope="col" className="py-1.5 pr-3 font-medium">Time (ms)</th>
                  <th scope="col" className="py-1.5 pr-3 font-medium">Lost</th>
                  <th scope="col" className="py-1.5 font-medium">Note</th>
                </tr>
              </thead>
              <tbody>
                {job.hops.map((h) => (
                  <tr key={h.hop} className="border-b border-border/60">
                    <td className="py-1 pr-3 tabular-nums">{h.hop}</td>
                    <td className="py-1 pr-3 tabular-nums">{h.address ?? 'No answer'}</td>
                    <td className="py-1 pr-3 tabular-nums">{formatMs(h.avg_ms)}</td>
                    <td className="py-1 pr-3 tabular-nums">{h.loss_pct}%</td>
                    <td className="py-1">{h.note ?? ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
        </div>
      </CardBody>
    </Card>
  )
}
