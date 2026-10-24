// Admin → Agent updates → Automatic updates (super admins; backend app/agent_auto.py). The version new installs get
// rolls out by itself: pilot devices, then 25 % of devices, then all, each after a soak time with enough successes
// and no failures. It pauses itself on failures (an Alerts-tab entry says why). Turning it on, Resume and "Next stage
// now" ask "confirm it's you"; pausing and turning it off never do.
import { useMemo, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { AlertTriangle, Check, FastForward, Pause, Play, Search, Settings2 } from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { absoluteTime, relativeTime } from '@/lib/format'
import { cn } from '@/lib/utils'
import {
  AUTO_LIMITS,
  autoActions,
  autoRunStatus,
  hoursLabel,
  locationLabel,
  pilotText,
  platformLabel,
  SOAK_HOUR_OPTIONS,
  stageText,
  type AgentUpdatesPage,
  type AutoPlatform,
  type AutoSettings,
  type AutoStage,
  type AutoUpdates,
} from '@/lib/agent-updates'
import { CollapsibleSection } from '@/components/ui/collapsible-section'
import { PcName } from '@/components/pc-name'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'

const QUERY_KEY = ['agent-updates']

function errorText(e: unknown): string {
  return e instanceof ApiError || e instanceof Error ? e.message : 'Something went wrong'
}

/** The three stages as a row of steps: done ✓, current (highlighted), next, skipped. */
function Stages({ stages }: { stages: AutoStage[] }) {
  return (
    <ol className="flex flex-wrap items-center gap-1.5" aria-label="Stages">
      {stages.map((s, i) => (
        <li key={s.key} className="flex items-center gap-1.5">
          {i > 0 ? <span className="text-subtle" aria-hidden>→</span> : null}
          <span
            className={cn(
              'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs',
              s.state === 'current' && 'border-primary bg-primary/10 font-medium text-text',
              s.state === 'done' && 'border-border text-muted',
              s.state === 'next' && 'border-dashed border-border text-subtle',
              s.state === 'skipped' && 'border-dashed border-border text-subtle line-through',
            )}
            aria-current={s.state === 'current' ? 'step' : undefined}
          >
            {s.state === 'done' ? <Check className="size-3" aria-hidden /> : null}
            {stageText(s)}
            <span className="sr-only">{s.state === 'current' ? ' (now)' : s.state === 'done' ? ' (done)' : ''}</span>
          </span>
        </li>
      ))}
    </ol>
  )
}

function PlatformBlock({ p, enabled, onChanged }: { p: AutoPlatform; enabled: boolean; onChanged: (a: AutoUpdates) => void }) {
  const toast = useToast()
  const run = p.run
  const act = autoActions(run)
  const name = platformLabel[p.platform]
  const m = useMutation({
    mutationFn: (what: 'pause' | 'resume' | 'advance') =>
      what === 'pause' ? api.pauseAgentAuto(p.platform) : what === 'resume' ? api.resumeAgentAuto(p.platform) : api.advanceAgentAuto(p.platform),
    onSuccess: (a, what) => {
      onChanged(a)
      toast.success(
        what === 'pause' ? `Automatic update (${name}) paused` : what === 'resume' ? `Automatic update (${name}) goes on` : `Automatic update (${name}) moved to the next stage`,
      )
    },
    onError: (e) => toast.error(errorText(e)),
  })
  return (
    <section className="flex flex-col gap-2 border-b border-border px-4 py-3 last:border-b-0" aria-label={`Automatic updates for ${name}`}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h3 className="text-sm font-medium">{name}</h3>
        {run ? (
          <>
            <span className="font-mono text-[12.5px] font-medium">{run.version}</span>
            <StatusBadge status={autoRunStatus(run)} />
          </>
        ) : null}
        <span className="text-xs text-muted">{p.target_version ? `Version: ${p.target_why}` : p.target_why}</span>
      </div>
      {run ? (
        <>
          <Stages stages={run.stages} />
          <p className="text-sm text-text" role={run.status === 'paused' ? 'alert' : undefined}>
            {run.status === 'paused' ? <AlertTriangle className="mr-1 inline size-4 text-warn" aria-hidden /> : null}
            {run.why}
          </p>
          <p className="text-xs text-muted">
            {run.updated} of {run.devices} devices it decides for run {run.version}
            {run.pending ? (
              <>
                {' ('}
                {run.pending}{' '}
                <Link to="/pending" className="font-medium text-link hover:underline">
                  waiting in Pending
                </Link>
                {')'}
              </>
            ) : null}
            {run.next_step_at ? (
              <>
                {' · '}next step{' '}
                <Tooltip content={absoluteTime(run.next_step_at)}>
                  <span tabIndex={0} className="rounded-sm underline decoration-dotted underline-offset-2">
                    {absoluteTime(run.next_step_at)}
                  </span>
                </Tooltip>
              </>
            ) : null}
            {run.accepted_failures ? ` · ${run.accepted_failures} failure(s) accepted` : ''}
          </p>
          {run.pilot_summary ? <p className="text-xs text-muted">{run.pilot_summary}</p> : null}
          {run.failed.length ? (
            <p className="text-xs text-crit">
              Failed: <span className="font-mono">{run.failed.join(', ')}</span>
            </p>
          ) : null}
          {run.needs_look?.length ? (
            // Request 142: the PC's own trouble; it never pauses the run.
            <div className="text-xs text-warn">
              <p className="font-medium">Needs a look on the PC (does not pause the update):</p>
              <ul className="mt-0.5 flex flex-col gap-0.5" aria-label="Needs a look on the PC">
                {run.needs_look.map((n) => (
                  <li key={n.hostname} className="break-words">
                    <span className="font-mono">{n.hostname}</span>: <span className="text-muted">{n.reason}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {act.pause || act.resume || act.advance ? (
            <div className="flex flex-wrap gap-2">
              {act.pause ? (
                <Button size="sm" icon={<Pause />} onClick={() => m.mutate('pause')} loading={m.isPending && m.variables === 'pause'}>
                  Pause automatic update
                </Button>
              ) : null}
              {act.resume ? (
                <Button
                  size="sm"
                  variant="primary"
                  icon={<Play />}
                  onClick={() => m.mutate('resume')}
                  loading={m.isPending && m.variables === 'resume'}
                  disabled={!enabled}
                  title={enabled ? 'Go on; the failures seen so far no longer count' : 'Turn automatic updates on first'}
                >
                  Resume automatic update
                </Button>
              ) : null}
              {act.advance ? (
                <Button size="sm" icon={<FastForward />} onClick={() => m.mutate('advance')} loading={m.isPending && m.variables === 'advance'}>
                  Next stage now
                </Button>
              ) : null}
            </div>
          ) : null}
          {run.history.length ? (
            <details className="text-xs text-muted">
              <summary className="cursor-pointer select-none text-subtle hover:text-text">History</summary>
              <ul className="mt-1 flex flex-col gap-0.5">
                {run.history.map((h, i) => (
                  <li key={`${h.at}-${i}`}>
                    <span className="text-subtle">{absoluteTime(h.at)}</span> · {h.text}
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
        </>
      ) : (
        <p className="text-sm text-muted">
          {enabled
            ? p.target_version
              ? `Starts within a minute with ${p.target_version}.`
              : 'Nothing to roll out yet.'
            : 'Nothing rolls out by itself while automatic updates are off.'}
        </p>
      )}
      <p className="text-xs text-subtle">{pilotText(p)}</p>
    </section>
  )
}

/** One number field (1-50). */
function NumberField({ label, help, value, onChange, min, max }: { label: string; help: string; value: number; onChange: (n: number) => void; min: number; max: number }) {
  return (
    <Field label={label} help={help}>
      {(p) => (
        <Input
          {...p}
          type="number"
          inputMode="numeric"
          min={min}
          max={max}
          value={Number.isFinite(value) ? value : ''}
          onChange={(e) => onChange(Math.round(Number(e.target.value)))}
          className="w-28"
        />
      )}
    </Field>
  )
}

function SettingsDialog({ auto, page, onOpenChange }: { auto: AutoUpdates; page: AgentUpdatesPage; onOpenChange: (v: boolean) => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [s, setS] = useState<AutoSettings>(auto.settings)
  const [search, setSearch] = useState('')
  const [error, setError] = useState<string | null>(null)
  const devices = useMemo(() => {
    const all = [...page.devices, ...(page.linux_devices ?? [])]
    const q = search.trim().toLowerCase()
    return all
      .filter((d) => !q || d.hostname.toLowerCase().includes(q) || (d.user_name ?? '').toLowerCase().includes(q) || (d.room_name ?? '').toLowerCase().includes(q) || s.pilot_device_ids.includes(d.device_id))
      .sort((a, b) => Number(s.pilot_device_ids.includes(b.device_id)) - Number(s.pilot_device_ids.includes(a.device_id)) || a.hostname.localeCompare(b.hostname))
  }, [page, search, s.pilot_device_ids])
  const soakOptions = SOAK_HOUR_OPTIONS.includes(s.soak_hours) ? SOAK_HOUR_OPTIONS : [...SOAK_HOUR_OPTIONS, s.soak_hours].sort((a, b) => a - b)
  const toggle = (id: number, on: boolean) =>
    setS((x) => ({ ...x, pilot_device_ids: on ? [...new Set([...x.pilot_device_ids, id])] : x.pilot_device_ids.filter((i) => i !== id) }))

  const m = useMutation({
    mutationFn: () => api.saveAgentAuto(s),
    onSuccess: (a) => {
      qc.setQueryData<AgentUpdatesPage>(QUERY_KEY, (old) => (old ? { ...old, automatic: a } : old))
      void qc.invalidateQueries({ queryKey: QUERY_KEY })
      toast.success(a.settings.enabled ? 'Automatic updates are on' : 'Automatic updates are off')
      onOpenChange(false)
    },
    onError: (e) => setError(errorText(e)),
  })
  const inRange = (n: number, [lo, hi]: readonly [number, number]) => Number.isInteger(n) && n >= lo && n <= hi
  const submit = () => {
    if (!inRange(s.min_successes, AUTO_LIMITS.successes) || !inRange(s.max_failures, AUTO_LIMITS.failures)) {
      setError('Use whole numbers from 1 to 50')
      return
    }
    if (s.pilot_device_ids.length > AUTO_LIMITS.pilots) {
      setError(`Pick at most ${AUTO_LIMITS.pilots} pilot devices`)
      return
    }
    setError(null)
    m.mutate()
  }

  return (
    <Dialog
      open
      onOpenChange={onOpenChange}
      size="detail"
      title="Automatic updates"
      description="The version new installs get (Releases) rolls out by itself: pilot devices, then 25 % of devices, then all. Updates never restart a PC."
      footer={
        <>
          <Button onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button variant="primary" onClick={submit} loading={m.isPending}>
            Save
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Checkbox
          checked={s.enabled}
          onCheckedChange={(v) => setS((x) => ({ ...x, enabled: v }))}
          label="Roll out new versions automatically"
          description="Turning it on asks you to confirm it's you. Off: an unfinished automatic update stops (PCs keep what they have)."
        />
        <Checkbox
          checked={s.market_hours_guard}
          onCheckedChange={(v) => setS((x) => ({ ...x, market_hours_guard: v }))}
          label="Trading PCs update only outside market hours"
          description="For every agent update, automatic or not. MCX's evening session (23:55 in the US winter) counts."
        />
        <Field label="Soak time per stage" help="How long a stage runs before the next one starts (if nothing failed).">
          {(p) => (
            <NativeSelect {...p} value={s.soak_hours} onChange={(e) => setS((x) => ({ ...x, soak_hours: Number(e.target.value) }))} className="w-44">
              {soakOptions.map((h) => (
                <option key={h} value={h}>
                  {hoursLabel(h)}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <div className="flex flex-wrap gap-4">
          <NumberField
            label="Successes needed"
            help="Devices of a stage that must run the new version first (all of them when there are fewer)."
            value={s.min_successes}
            min={AUTO_LIMITS.successes[0]}
            max={AUTO_LIMITS.successes[1]}
            onChange={(n) => setS((x) => ({ ...x, min_successes: n }))}
          />
          <NumberField
            label="Pause after failures"
            help="Failed devices that pause it. A PC that refuses the package pauses it at once."
            value={s.max_failures}
            min={AUTO_LIMITS.failures[0]}
            max={AUTO_LIMITS.failures[1]}
            onChange={(n) => setS((x) => ({ ...x, max_failures: n }))}
          />
        </div>
        <div className="flex flex-col gap-2">
          <p className="text-sm font-medium text-text">Pilot devices</p>
          <p className="text-xs text-subtle">
            {s.pilot_device_ids.length === 0
              ? 'None picked: the devices in rooms named "Lab" or "Test" are the pilots (none there: 5 online PCs that are not trading PCs).'
              : `${s.pilot_device_ids.length} picked. They get each new version first.`}
          </p>
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
            <Input aria-label="Find a pilot device" placeholder="Find a device or room…" className="pl-8" value={search} onChange={(e) => setSearch(e.target.value)} />
          </div>
          <div className="max-h-56 overflow-y-auto rounded-md border border-border p-2" role="group" aria-label="Pilot devices">
            {devices.length === 0 ? (
              <p className="px-1 py-2 text-sm text-muted">No device matches.</p>
            ) : (
              <div className="flex flex-col gap-2">
                {devices.map((d) => (
                  <Checkbox
                    key={d.device_id}
                    checked={s.pilot_device_ids.includes(d.device_id)}
                    onCheckedChange={(v) => toggle(d.device_id, v)}
                    label={
                      <PcName name={d.hostname} user={d.user_name}>
                        <span className="font-mono text-[12.5px]">{d.hostname}</span>
                      </PcName>
                    }
                    description={locationLabel(d)}
                  />
                ))}
              </div>
            )}
          </div>
        </div>
        {error ? (
          <p role="alert" className="flex items-center gap-1.5 text-sm text-crit">
            <AlertTriangle className="size-4 shrink-0" aria-hidden />
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}

export function AutomaticUpdatesCard({ page }: { page: AgentUpdatesPage }) {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const auto = page.automatic
  if (!auto) return null
  const on = auto.settings.enabled
  const changed = (a: AutoUpdates) => {
    qc.setQueryData<AgentUpdatesPage>(QUERY_KEY, (old) => (old ? { ...old, automatic: a } : old))
    void qc.invalidateQueries({ queryKey: QUERY_KEY })
  }
  const s = auto.settings
  return (
    <>
    <CollapsibleSection
      id="automatic"
      title="Automatic updates"
      badge={<StatusBadge status={on ? { kind: 'ok', label: 'On' } : { kind: 'unknown', label: 'Off' }} />}
      defaultOpen
      attention={auto.platforms.some((p) => p.run?.status === 'paused' || (p.run?.failed.length ?? 0) > 0)}
        description={`Pilot devices, then 25 %, then all: each stage after ${hoursLabel(s.soak_hours)} with at least ${s.min_successes} updated and none failed. Pauses itself after ${s.max_failures} failed. ${s.market_hours_guard ? 'Trading PCs update after the market closes.' : 'Trading PCs may update during market hours.'}`}
        actions={
          <Button size="sm" icon={<Settings2 />} onClick={() => setOpen(true)}>
            Automatic updates settings
          </Button>
        }
    >
      {auto.platforms.map((p) => (
        <PlatformBlock key={p.platform} p={p} enabled={on} onChanged={changed} />
      ))}
      <p className="px-4 pb-3 pt-1 text-xs text-subtle">
        Manual rollouts below win over the automatic one for their devices. Updated {relativeTime(auto.as_of)}.
      </p>
    </CollapsibleSection>
    {open ? <SettingsDialog auto={auto} page={page} onOpenChange={setOpen} /> : null}
    </>
  )
}
