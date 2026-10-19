// Power schedules: scheduled shutdown / restart per branch, room or device, with exclusions (req 28). Each run
// becomes a job (Jobs page); "never switch off" devices are always left out and the guard rules apply.
import { useDeferredValue, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertCircle, CalendarClock, Eye, Pencil, Play, Plus, Trash2, X } from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { absoluteTime, DASH, relativeTime } from '@/lib/format'
import { controlDevices, type ControlDevice } from '@/lib/jobs'
import { plural } from '@/lib/locations'
import { useTree } from '@/lib/queries'
import {
  DAY_KEYS,
  dayLong,
  dayShort,
  emptySchedule,
  jobPath,
  nextRunLabel,
  POWER_TYPES,
  powerApi,
  runSummary,
  scheduleActionLabel,
  scheduleInput,
  scheduleWhen,
  targetKindLabel,
  targetSummary,
  usePowerSchedules,
  validateSchedule,
  WEEKDAYS,
  warnChoices,
  warnLabel,
  type DayKey,
  type PowerJob,
  type PowerSchedule,
  type PowerScheduleInput,
  type PreviewDevice,
  type ScheduleTarget,
} from '@/lib/power'
import type { Branch } from '@/lib/types'
import { cn } from '@/lib/utils'
import { PcName } from '@/components/pc-name'
import { Button, ButtonLink } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Dialog } from '@/components/ui/dialog'
import { Banner, EmptyState, ErrorState, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { ExportButton } from '@/components/export/export-button'

type Editing = PowerSchedule | 'new' | null

export function PowerSchedulesPage() {
  const q = usePowerSchedules()
  const [editing, setEditing] = useState<Editing>(null)
  const [previewing, setPreviewing] = useState<PowerSchedule | null>(null)
  const [running, setRunning] = useState<PowerSchedule | null>(null)
  const [removing, setRemoving] = useState<PowerSchedule | null>(null)
  const warnDefault = q.data?.warn_minutes_default ?? 5

  // Phones (like the Jobs page): the name column takes the space and shows the hidden columns as sub-lines.
  const cols: Column<PowerSchedule>[] = [
    {
      key: 'name',
      header: 'Name',
      sort: (s) => s.name,
      fill: true,
      className: 'min-w-36',
      cell: (s) => (
        <div className="flex min-w-0 flex-col">
          <span className="flex min-w-0 items-center gap-2">
            <span className="truncate text-text" title={s.name}>
              {s.name}
            </span>
            {s.enabled ? null : (
              <span className="sm:hidden">
                <StatusBadge status={{ kind: 'unknown', label: 'Paused' }} />
              </span>
            )}
          </span>
          <span className="block truncate text-xs text-subtle sm:hidden">
            {scheduleActionLabel[s.action]} · {scheduleWhen(s)}
          </span>
          <span className="block truncate text-xs text-subtle md:hidden" title={targetSummary(s)}>
            {targetSummary(s)}
          </span>
        </div>
      ),
    },
    { key: 'action', header: 'Action', sort: (s) => s.action, cell: (s) => scheduleActionLabel[s.action], hideBelow: 'sm' },
    { key: 'when', header: 'When (India time)', sort: (s) => s.time_ist, cell: (s) => scheduleWhen(s), hideBelow: 'sm' },
    {
      key: 'targets',
      header: 'Devices',
      hideBelow: 'md',
      cell: (s) => (
        <span className="block max-w-64 truncate text-muted" title={targetSummary(s)}>
          {targetSummary(s)}
        </span>
      ),
    },
    {
      key: 'next',
      header: 'Next run',
      sort: (s) => (s.enabled ? (s.next_run_at ?? '~') : '~~'),
      cell: (s) => <span className="text-muted">{nextRunLabel(s)}</span>,
      hideBelow: 'md',
    },
    {
      key: 'last',
      header: 'Last run',
      sort: (s) => s.last_run_at,
      hideBelow: 'lg',
      cell: (s) =>
        s.last_job_id ? (
          <Link to={jobPath(s.last_job_id)} className="text-link hover:underline" title={s.last_run_at ? absoluteTime(s.last_run_at) : undefined}>
            {s.last_run_at ? relativeTime(s.last_run_at) : 'Run now'} · job #{s.last_job_id}
          </Link>
        ) : (
          'Never'
        ),
    },
    {
      key: 'enabled',
      header: 'Status',
      hideBelow: 'sm',
      sort: (s) => (s.enabled ? 0 : 1),
      cell: (s) => <StatusBadge status={s.enabled ? { kind: 'ok', label: 'On' } : { kind: 'unknown', label: 'Paused' }} />,
    },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      align: 'right',
      cell: (s) => (
        <span className="inline-flex gap-1">
          <Tooltip content="Preview">
            <Button size="icon-sm" variant="ghost" aria-label={`Preview ${s.name}`} onClick={() => setPreviewing(s)}>
              <Eye />
            </Button>
          </Tooltip>
          <Tooltip content="Run now">
            <Button size="icon-sm" variant="ghost" aria-label={`Run ${s.name} now`} onClick={() => setRunning(s)}>
              <Play />
            </Button>
          </Tooltip>
          <Tooltip content="Edit">
            <Button size="icon-sm" variant="ghost" aria-label={`Edit ${s.name}`} onClick={() => setEditing(s)}>
              <Pencil />
            </Button>
          </Tooltip>
          <Tooltip content="Delete">
            <Button size="icon-sm" variant="ghost" aria-label={`Delete ${s.name}`} onClick={() => setRemoving(s)}>
              <Trash2 />
            </Button>
          </Tooltip>
        </span>
      ),
    },
  ]

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Power schedules"
        description="Shut down or restart groups of PCs at a set time. Devices marked “never switch off” are always left out, and the power rules apply (RDP servers and shared PCs with users, Remote Desktop sessions, trading PCs in market hours). A PC that is off at that time is not switched later."
        actions={
          <>
            <ExportButton page="power-schedules" />
            <Button variant="primary" icon={<Plus />} onClick={() => setEditing('new')}>
              Add schedule
            </Button>
          </>
        }
      />
      <Card>
        {q.isError && !q.data ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : (
          <DataTable
            caption="Power schedules"
            rows={q.data?.items}
            loading={q.isLoading}
            columns={cols}
            rowKey={(s) => s.id}
            initialSort={{ key: 'when', dir: 'asc' }}
            empty={
              <EmptyState
                icon={<CalendarClock />}
                title="No power schedules yet"
                action={
                  <Button variant="primary" icon={<Plus />} onClick={() => setEditing('new')}>
                    Add schedule
                  </Button>
                }
              >
                For example: shut down the branch PCs at 21:00 on weekdays, with a 5-minute warning.
              </EmptyState>
            }
          />
        )}
      </Card>
      {editing ? (
        <ScheduleDialog
          key={editing === 'new' ? 'new' : editing.id}
          schedule={editing === 'new' ? null : editing}
          warnDefault={warnDefault}
          onClose={() => setEditing(null)}
        />
      ) : null}
      {previewing ? <PreviewDialog key={previewing.id} schedule={previewing} onClose={() => setPreviewing(null)} /> : null}
      {running ? <RunNowDialog key={running.id} schedule={running} onClose={() => setRunning(null)} /> : null}
      {removing ? <DeleteDialog key={removing.id} schedule={removing} onClose={() => setRemoving(null)} /> : null}
    </div>
  )
}

// ---- add / edit ----------------------------------------------------------------------------------------------------

/** A labelled group of controls (checkbox lists, day buttons): legend above, help or error below. */
function Group({ legend, help, error, children }: { legend: string; help?: ReactNode; error?: string; children: ReactNode }) {
  return (
    <fieldset className="flex min-w-0 flex-col gap-1.5">
      <legend className="mb-1.5 text-sm font-medium text-text">{legend}</legend>
      {children}
      {error ? (
        <p className="flex items-center gap-1 text-xs text-crit">
          <AlertCircle className="size-3.5" aria-hidden />
          {error}
        </p>
      ) : help ? (
        <p className="text-xs text-subtle">{help}</p>
      ) : null}
    </fieldset>
  )
}

function toggle(ids: number[], id: number, on: boolean): number[] {
  return on ? [...new Set([...ids, id])] : ids.filter((x) => x !== id)
}

function ScheduleDialog({ schedule, warnDefault, onClose }: { schedule: PowerSchedule | null; warnDefault: number; onClose: () => void }) {
  const { user, isSuperAdmin } = useAuth()
  const tree = useTree()
  const qc = useQueryClient()
  const toast = useToast()
  const [v, setV] = useState<PowerScheduleInput>(() => (schedule ? scheduleInput(schedule) : emptySchedule(warnDefault)))
  const [names, setNames] = useState<Record<number, string>>(() => {
    const out: Record<number, string> = {}
    for (const r of [...(schedule?.target === 'devices' ? schedule.targets : []), ...(schedule?.excludes ?? [])]) out[r.id] = r.name
    return out
  })
  const [errors, setErrors] = useState<ReturnType<typeof validateSchedule>>({})
  const [error, setError] = useState<string | null>(null)
  const seesAll = isSuperAdmin || !!user?.scope.all
  const set = <K extends keyof PowerScheduleInput>(k: K, value: PowerScheduleInput[K]) => {
    setV((x) => ({ ...x, [k]: value }))
    setErrors((e) => (e[k] ? { ...e, [k]: undefined } : e)) // a field's error goes once it is changed
  }

  const save = useMutation({
    mutationFn: () => (schedule ? powerApi.updateSchedule(schedule.id, v) : powerApi.createSchedule(v)),
    onSuccess: (s) => {
      toast.success(schedule ? `${s.name} saved` : `${s.name} added`)
      void qc.invalidateQueries({ queryKey: ['power-schedules'] })
      onClose()
    },
    onError: (e) => setError(e instanceof Error ? e.message : 'Could not save the schedule'),
  })

  const submit = () => {
    const found = validateSchedule(v)
    setErrors(found)
    setError(null)
    if (Object.keys(found).length === 0) save.mutate()
  }

  const targets: ScheduleTarget[] = seesAll ? ['rooms', 'branches', 'devices', 'all'] : ['rooms', 'branches', 'devices']
  const placeTarget = v.target === 'branches' || v.target === 'rooms'
  // The room / branch counts: only devices a schedule can switch (approved, with the Orbit agent), not the tree's totals.
  const switchable = useQuery({
    queryKey: ['control-devices', 'power.schedule'],
    queryFn: () => controlDevices('power.schedule'),
    enabled: placeTarget,
    staleTime: 30_000,
  })
  const counts = switchable.data ? agentCounts(switchable.data.items) : null

  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={schedule ? `Edit ${schedule.name}` : 'Add power schedule'}
      description="Runs once a day at the time below (India time). Changes need your password."
      size="detail"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={submit} loading={save.isPending}>
            {schedule ? 'Save changes' : 'Add schedule'}
          </Button>
        </>
      }
    >
      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
      >
        <Field label="Name" error={errors.name}>
          {(p) => <Input {...p} value={v.name} maxLength={120} placeholder="Evening shutdown" onChange={(e) => set('name', e.target.value)} />}
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Action">
            {(p) => (
              <NativeSelect {...p} value={v.action} onChange={(e) => set('action', e.target.value as PowerScheduleInput['action'])}>
                <option value="shutdown">Shut down</option>
                <option value="restart">Restart</option>
              </NativeSelect>
            )}
          </Field>
          <Field label="Time (India time)" error={errors.time_ist}>
            {(p) => <Input {...p} type="time" step={60} value={v.time_ist} onChange={(e) => set('time_ist', e.target.value)} />}
          </Field>
        </div>
        <Group legend="Days" error={errors.days}>
          <div className="flex flex-wrap gap-1.5">
            {DAY_KEYS.map((day) => {
              const on = v.days.includes(day)
              return (
                <button
                  key={day}
                  type="button"
                  aria-pressed={on}
                  title={dayLong[day]}
                  onClick={() => set('days', on ? v.days.filter((x) => x !== day) : DAY_KEYS.filter((x) => x === day || v.days.includes(x)))}
                  className={cn(
                    'h-8 min-w-12 rounded-md border px-2.5 text-sm font-medium transition-colors duration-[120ms]',
                    on ? 'border-primary bg-primary text-on-primary' : 'border-border-strong bg-surface text-text hover:bg-surface-2',
                  )}
                >
                  {dayShort[day]}
                </button>
              )
            })}
            <Button size="md" variant="ghost" onClick={() => set('days', [...WEEKDAYS])}>
              Weekdays
            </Button>
            <Button size="md" variant="ghost" onClick={() => set('days', [...DAY_KEYS] as DayKey[])}>
              Every day
            </Button>
          </div>
        </Group>
        <Field label="Which devices">
          {(p) => (
            <NativeSelect
              {...p}
              value={v.target}
              onChange={(e) => {
                setV((x) => ({ ...x, target: e.target.value as ScheduleTarget, target_ids: [] }))
                setErrors((er) => ({ ...er, target_ids: undefined }))
              }}
            >
              {targets.map((t) => (
                <option key={t} value={t}>
                  {targetKindLabel(t)}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        {placeTarget ? (
          <Group legend={v.target === 'branches' ? 'Branches' : 'Rooms'} error={errors.target_ids}>
            {tree.isLoading ? (
              <Skeleton className="h-24 w-full" />
            ) : (
              <PlacePicker
                branches={tree.data ?? []}
                kind={v.target as 'branches' | 'rooms'}
                counts={counts}
                selected={v.target_ids}
                onChange={(ids) => set('target_ids', ids)}
              />
            )}
          </Group>
        ) : null}
        {v.target === 'devices' ? (
          <DevicePicker
            label="Devices"
            error={errors.target_ids}
            selected={v.target_ids}
            names={names}
            onChange={(ids, more) => {
              set('target_ids', ids)
              setNames((n) => ({ ...n, ...more }))
            }}
          />
        ) : null}
        {v.target === 'all' ? (
          <p className="text-sm text-muted">Every approved PC and server with the Orbit agent, in every branch.</p>
        ) : null}
        <DevicePicker
          label="Leave out these devices"
          help="Optional. Devices marked “never switch off” are always left out."
          selected={v.exclude_device_ids}
          names={names}
          onChange={(ids, more) => {
            set('exclude_device_ids', ids)
            setNames((n) => ({ ...n, ...more }))
          }}
        />
        <Field label="Warning before" help="The logged-in users see a countdown with this time.">
          {(p) => (
            <NativeSelect {...p} value={v.warn_minutes} onChange={(e) => set('warn_minutes', Number(e.target.value))}>
              {warnChoices(warnDefault).map((m) => (
                <option key={m} value={m}>
                  {warnLabel(m)}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Checkbox
          checked={v.skip_if_user_active}
          onCheckedChange={(on) => set('skip_if_user_active', on)}
          label="Skip PCs where someone is logged in"
          description="Off: they get the warning and are switched off anyway. The power rules always refuse: RDP servers and shared PCs with users, any PC or server with a Remote Desktop session or two or more sessions, and trading PCs (on a trading network or marked “Trading PC”) while the market is open. Devices marked “never switch off” are always left out."
        />
        <Checkbox checked={v.enabled} onCheckedChange={(on) => set('enabled', on)} label="Schedule is on" description="Off: it keeps its settings but doesn’t run." />
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
        {/* Enter in a text field submits the form. */}
        <button type="submit" className="hidden" aria-hidden tabIndex={-1} />
      </form>
    </Dialog>
  )
}

interface AgentCounts {
  branches: Map<number, number>
  rooms: Map<number, number>
}

/** Devices a schedule can switch per branch and room (PCs and servers with the Orbit agent; agentless rows can't). */
function agentCounts(devices: ControlDevice[]): AgentCounts {
  const out: AgentCounts = { branches: new Map(), rooms: new Map() }
  for (const d of devices) {
    if (!POWER_TYPES.includes(d.type)) continue
    if (d.branch_id !== null) out.branches.set(d.branch_id, (out.branches.get(d.branch_id) ?? 0) + 1)
    if (d.room_id !== null) out.rooms.set(d.room_id, (out.rooms.get(d.room_id) ?? 0) + 1)
  }
  return out
}

/** "4 devices with the Orbit agent"; nothing while the counts load. */
function agentText(counts: Map<number, number> | undefined, id: number): string | undefined {
  return counts ? `${plural(counts.get(id) ?? 0, 'device')} with the Orbit agent` : undefined
}

/** Branches or rooms (grouped by branch) as checkboxes; only what the user can see. */
function PlacePicker({
  branches,
  kind,
  counts,
  selected,
  onChange,
}: {
  branches: Branch[]
  kind: 'branches' | 'rooms'
  counts: AgentCounts | null
  selected: number[]
  onChange: (ids: number[]) => void
}) {
  if (branches.length === 0) return <p className="text-sm text-muted">No branches you can manage.</p>
  if (kind === 'branches')
    return (
      <div className="grid gap-2 sm:grid-cols-2">
        {branches.map((b) => (
          <Checkbox
            key={b.id}
            checked={selected.includes(b.id)}
            onCheckedChange={(on) => onChange(toggle(selected, b.id, on))}
            label={b.name}
            description={agentText(counts?.branches, b.id)}
          />
        ))}
      </div>
    )
  return (
    <div className="flex max-h-64 flex-col gap-3 overflow-y-auto rounded-md border border-border p-3" tabIndex={0} role="group" aria-label="Rooms">
      {branches
        .filter((b) => b.rooms.length > 0)
        .map((b) => (
          <div key={b.id} className="flex flex-col gap-2">
            <p className="text-xs font-medium uppercase tracking-[0.04em] text-subtle">{b.name}</p>
            <div className="grid gap-2 sm:grid-cols-2">
              {b.rooms.map((r) => (
                <Checkbox
                  key={r.id}
                  checked={selected.includes(r.id)}
                  onCheckedChange={(on) => onChange(toggle(selected, r.id, on))}
                  label={r.name}
                  description={[`${b.code}-${r.code}`, agentText(counts?.rooms, r.id)].filter(Boolean).join(' · ')}
                />
              ))}
            </div>
          </div>
        ))}
    </div>
  )
}

/** Search approved agent PCs / servers by name and pick them; picked ones show as removable chips. */
function DevicePicker({
  label,
  help,
  error,
  selected,
  names,
  onChange,
}: {
  label: string
  help?: string
  error?: string
  selected: number[]
  names: Record<number, string>
  onChange: (ids: number[], names: Record<number, string>) => void
}) {
  const [text, setText] = useState('')
  const q = useDeferredValue(text.trim())
  const found = useQuery({
    queryKey: ['power-device-search', q],
    queryFn: () => api.devices({ q, state: 'approved', limit: 30 }),
    enabled: q.length >= 2,
    staleTime: 30_000,
  })
  const results = (found.data?.items ?? [])
    .filter((d) => POWER_TYPES.includes(d.type) && (d.discovered_by ?? 'agent') === 'agent')
    .slice(0, 8)

  return (
    <div className="flex flex-col gap-2">
      <Field label={label} help={help} error={error}>
        {(p) => <Input {...p} type="search" value={text} placeholder="Type 2 or more letters of a device name" onChange={(e) => setText(e.target.value)} />}
      </Field>
      {q.length >= 2 ? (
        <div className="rounded-md border border-border p-2">
          {found.isLoading ? (
            <Skeleton className="h-6 w-full" />
          ) : results.length === 0 ? (
            <p className="px-1 text-sm text-muted">No PC or server with the Orbit agent matches “{q}”.</p>
          ) : (
            <div className="flex flex-col gap-1.5">
              {results.map((d) => (
                <Checkbox
                  key={d.id}
                  checked={selected.includes(d.id)}
                  onCheckedChange={(on) => onChange(toggle(selected, d.id, on), { [d.id]: d.hostname })}
                  label={
                    <PcName name={d.hostname} user={d.user_name}>
                      <span className="font-mono text-[12.5px]">{d.hostname}</span>
                    </PcName>
                  }
                  description={[d.branch_name, d.room_name].filter(Boolean).join(' → ') || undefined}
                />
              ))}
            </div>
          )}
        </div>
      ) : null}
      {selected.length > 0 ? (
        <ul className="flex flex-wrap gap-1.5" aria-label={`${label}: picked`}>
          {selected.map((id) => (
            <li key={id} className="inline-flex h-7 items-center gap-1 rounded-sm border border-border bg-surface-2 pl-2 text-sm">
              <span className="font-mono text-[12.5px]">{names[id] ?? `#${id}`}</span>
              <Button
                size="icon-sm"
                variant="ghost"
                className="size-6"
                aria-label={`Remove ${names[id] ?? `device ${id}`}`}
                onClick={() => onChange(selected.filter((x) => x !== id), {})}
              >
                <X />
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  )
}

// ---- preview, run now, delete --------------------------------------------------------------------------------------

function PreviewList({ title, rows, empty }: { title: string; rows: PreviewDevice[]; empty: string }) {
  return (
    <section className="flex flex-col gap-1.5">
      <h3 className="text-sm font-medium">
        {title} <span className="font-normal text-subtle">({rows.length})</span>
      </h3>
      {rows.length === 0 ? (
        <p className="text-sm text-subtle">{empty}</p>
      ) : (
        <ul className="max-h-48 overflow-y-auto rounded-md border border-border" tabIndex={0} aria-label={title}>
          {rows.map((d) => (
            <li key={d.id} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 border-b border-border px-3 py-1.5 text-sm last:border-b-0">
              <span className="min-w-0">
                <Link to={`/devices/${d.id}`} className="font-mono text-[12.5px] text-link hover:underline">
                  {d.hostname}
                </Link>
                <span className="ml-2 text-xs text-subtle">{[d.branch_name, d.room_name].filter(Boolean).join(' → ') || DASH}</span>
              </span>
              {d.reason ? <span className="text-xs text-muted">{d.reason}</span> : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

function PreviewDialog({ schedule, onClose }: { schedule: PowerSchedule; onClose: () => void }) {
  const q = useQuery({ queryKey: ['power-preview', schedule.id], queryFn: () => powerApi.preview(schedule.id), staleTime: 0 })
  const verb = schedule.action === 'restart' ? 'restart' : 'shut down'
  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={`Preview ${schedule.name}`}
      description={`What a run would do now: ${scheduleWhen(schedule)}, ${targetSummary(schedule)}.`}
      size="detail"
      footer={<Button onClick={onClose}>Close</Button>}
    >
      {q.isLoading ? (
        <div className="flex flex-col gap-3">
          <Skeleton className="h-5 w-48" />
          <Skeleton className="h-24 w-full" />
        </div>
      ) : q.isError || !q.data ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <div className="flex flex-col gap-4">
          <p className="text-sm text-muted">
            Checked {absoluteTime(q.data.as_of)}. Who is logged in and the market hours change during the day, so the real
            run can differ.
          </p>
          <PreviewList title={`Would ${verb} now`} rows={q.data.included} empty="No device would be switched now." />
          <PreviewList title="Refused by the power rules" rows={q.data.refused} empty="None." />
          <PreviewList title="Skipped" rows={q.data.skipped} empty="None." />
          <PreviewList title="Left out" rows={q.data.left_out} empty="None." />
        </div>
      )}
    </Dialog>
  )
}

function RunNowDialog({ schedule, onClose }: { schedule: PowerSchedule; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [job, setJob] = useState<PowerJob | null>(null)
  const [error, setError] = useState<string | null>(null)
  const run = useMutation({
    mutationFn: () => powerApi.runNow(schedule.id),
    onSuccess: (j) => {
      setJob(j)
      toast.success(`${schedule.name} started: ${runSummary(j)}`)
      void qc.invalidateQueries({ queryKey: ['power-schedules'] })
      void qc.invalidateQueries({ queryKey: ['jobs'] })
    },
    onError: (e) => setError(e instanceof Error ? e.message : 'Could not start it'),
  })
  const verb = schedule.action === 'restart' ? 'restarts' : 'shuts down'
  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={`Run ${schedule.name} now?`}
      footer={
        job ? (
          <>
            <ButtonLink to={jobPath(job.id)} variant="secondary">
              Open the job
            </ButtonLink>
            <Button variant="primary" onClick={onClose}>
              Close
            </Button>
          </>
        ) : (
          <>
            <Button onClick={onClose}>Cancel</Button>
            <Button variant="danger-solid" onClick={() => run.mutate()} loading={run.isPending}>
              Run now
            </Button>
          </>
        )
      }
    >
      {job ? (
        <Banner kind="ok" title="Started">
          {runSummary(job)}. The job shows each device.
        </Banner>
      ) : (
        <div className="flex flex-col gap-3 text-base text-muted">
          <p>
            Orbit {verb} the devices of this schedule now ({targetSummary(schedule)}), with its rules
            {schedule.warn_minutes > 0 ? ` and a ${schedule.warn_minutes}-minute warning` : ' and no warning'}. The daily run
            still happens at {schedule.time_ist}.
          </p>
          <p className="text-sm">Use Preview first to see which devices it would switch.</p>
          {error ? (
            <p role="alert" className="text-sm text-crit">
              {error}
            </p>
          ) : null}
        </div>
      )}
    </Dialog>
  )
}

function DeleteDialog({ schedule, onClose }: { schedule: PowerSchedule; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [error, setError] = useState<string | null>(null)
  const del = useMutation({
    mutationFn: () => powerApi.deleteSchedule(schedule.id),
    onSuccess: () => {
      toast.success(`${schedule.name} deleted`)
      void qc.invalidateQueries({ queryKey: ['power-schedules'] })
      onClose()
    },
    onError: (e) => setError(e instanceof Error ? e.message : 'Could not delete the schedule'),
  })
  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={`Delete ${schedule.name}?`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger-solid" onClick={() => del.mutate()} loading={del.isPending}>
            Delete schedule
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-3 text-base text-muted">
        <p>The schedule stops running. Jobs it already ran stay on the Jobs page.</p>
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}
