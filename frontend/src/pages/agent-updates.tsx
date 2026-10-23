// Admin → Agent updates (super admins only): signed agent versions, staged rollouts, pause / resume / roll back,
// and every PC's update state. Packages are built and signed on the host PC (Publish-OrbitAgentUpdate.ps1, or a
// release bundle from New-OrbitRelease.ps1 uploaded under Releases, pages/agent-releases.tsx); this page only checks
// signatures and decides who gets which version.
import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Pause, Play, RotateCcw, Rocket, Search, ShieldCheck, SlidersHorizontal, UserRoundX } from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { useTree } from '@/lib/queries'
import { absoluteTime, DASH, relativeTime } from '@/lib/format'
import {
  agentStateStatus,
  allTargetLabel,
  canPauseRollout,
  canRollBackTo,
  DEVICE_SORT_OPTIONS,
  formatSize,
  helperVersionSortKey,
  isOutdatedDevice,
  latestFor,
  linuxAgentNote,
  locationLabel,
  newestManualIds,
  nextStage,
  nextStageOffer,
  notCheckingInHint,
  pickableDevices,
  STAGE_LABELS,
  suggestTestPcs,
  type RolloutStage,
  PERCENT_OPTIONS,
  platformLabel,
  platformOf,
  rolloutStatus,
  STATE_ORDER,
  targetLabel,
  targetSummary,
  type AgentDevice,
  type AgentDeviceState,
  type AgentPlatform,
  type AgentRollout,
  type AgentUpdatesPage,
  type AgentVersion,
  type DeviceSortMode,
  type LinuxAgentDevice,
  type RolloutKind,
  type RolloutTarget,
} from '@/lib/agent-updates'
import { Card } from '@/components/ui/card'
import { PcName } from '@/components/pc-name'
import { Button } from '@/components/ui/button'
import { DataTable, type Column } from '@/components/ui/data-table'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { EmptyState, ErrorState, Freshness, PageHeader } from '@/components/ui/feedback'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { Popover } from '@/components/ui/popover'
import { StatTile } from '@/components/ui/stat-tile'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { OverflowList } from '@/components/overflow-list'
import { PlatformBadge } from '@/components/platform-badge'
import { ExportButton } from '@/components/export/export-button'
import { CollapsibleSection } from '@/components/ui/collapsible-section'
import { ReleasesCard } from './agent-releases'
import { AutomaticUpdatesCard } from './agent-auto'

const QUERY_KEY = ['agent-updates']

function useAgentUpdates() {
  return useQuery({ queryKey: QUERY_KEY, queryFn: api.agentUpdates, refetchInterval: 30_000, staleTime: 15_000 })
}

function errorText(e: unknown): string {
  return e instanceof ApiError || e instanceof Error ? e.message : 'Something went wrong'
}

function When({ ts }: { ts: string | null }) {
  if (!ts) return <span className="text-subtle">Never</span>
  return (
    <Tooltip content={absoluteTime(ts)}>
      <span className="text-muted">{relativeTime(ts)}</span>
    </Tooltip>
  )
}

/** Status badge that opens an explanation (and the error text) by click, tap or keyboard. */
function StateBadge({ d }: { d: AgentDevice }) {
  const s = agentStateStatus[d.state]
  return (
    <Popover
      title={`${d.hostname}: ${s.label}`}
      trigger={
        <button type="button" className="rounded-sm" aria-label={`${s.label}. Show details for ${d.hostname}`}>
          <StatusBadge status={s} />
        </button>
      }
    >
      <div className="flex flex-col gap-2 px-3 py-2">
        <p className="text-muted">{s.help}</p>
        {d.error ? <p className="break-words font-mono text-xs text-text">{d.error}</p> : null}
      </div>
    </Popover>
  )
}

/** Release notes cut to the column with "…": hover shows them all (title); click, tap or Enter opens a popover. */
function NotesCell({ version, notes }: { version: string; notes: string }) {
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

// ---------------------------------------------------------------------------------------------- rollout dialog

function RolloutDialog({
  open,
  onOpenChange,
  version,
  platform,
  kind,
  page,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  version: string
  platform: AgentPlatform
  kind: RolloutKind
  page: AgentUpdatesPage
}) {
  const tree = useTree()
  const qc = useQueryClient()
  const toast = useToast()
  const platformDevices = useMemo(() => pickableDevices(page, platform), [page, platform])
  // Request 118: suggest the next stage of this version (2 test PCs → one room → all); the admin starts each one.
  const staged = kind === 'update'
  const stage = staged ? nextStage(page.rollouts, version, platform) : 3
  const stageTarget: Record<RolloutStage, RolloutTarget> = { 1: 'devices', 2: 'rooms', 3: 'all' }
  const [target, setTarget] = useState<RolloutTarget>(kind === 'rollback' ? 'all' : stageTarget[stage])
  const [ids, setIds] = useState<number[]>(() => (staged && stage === 1 ? suggestTestPcs(platformDevices) : []))
  const [percent, setPercent] = useState(100)
  const [search, setSearch] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [stagesOk, setStagesOk] = useState(false)
  const needsStagesOk = staged && target === 'all' && stage < 3
  // Branches and rooms with no device of this platform are not offered (matched by name).
  const branches = useMemo(() => {
    const names = new Set(platformDevices.map((d) => d.branch_name ?? ''))
    const rooms = new Set(platformDevices.map((d) => `${d.branch_name ?? ''}|${d.room_name ?? ''}`))
    return (tree.data ?? [])
      .filter((b) => names.has(b.name))
      .map((b) => ({ ...b, rooms: b.rooms.filter((r) => rooms.has(`${b.name}|${r.name}`)) }))
  }, [tree.data, platformDevices])

  const devices = useMemo(() => {
    const q = search.trim().toLowerCase()
    return platformDevices
      .filter(
        (d) =>
          !q || d.hostname.toLowerCase().includes(q) || (d.user_name ?? '').toLowerCase().includes(q) || (d.room_name ?? '').toLowerCase().includes(q),
      )
      .slice()
      .sort((a, b) => a.hostname.localeCompare(b.hostname))
  }, [platformDevices, search])

  const toggle = (id: number, on: boolean) => setIds((xs) => (on ? [...new Set([...xs, id])] : xs.filter((x) => x !== id)))
  const pickTarget = (t: RolloutTarget) => {
    setTarget(t)
    setIds([])
    setError(null)
  }
  const pickStage = (s: RolloutStage) => {
    pickTarget(stageTarget[s])
    if (s === 1) setIds(suggestTestPcs(platformDevices))
  }

  const m = useMutation({
    mutationFn: () => api.createAgentRollout({ version, platform, kind, target, target_ids: target === 'all' ? [] : ids, percent }),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: QUERY_KEY })
      toast.success(`${kind === 'rollback' ? 'Rollback' : 'Rollout'} of ${version} started: ${targetSummary(r)}`)
      onOpenChange(false)
    },
    onError: (e) => setError(errorText(e)),
  })

  const submit = () => {
    if (target !== 'all' && ids.length === 0) {
      setError(target === 'devices' ? 'Pick at least one device' : `Pick at least one ${target === 'branches' ? 'branch' : 'room'}`)
      return
    }
    if (needsStagesOk && !stagesOk) {
      setError('Tick "Stages 1 and 2 went well" first, or start with test PCs or one room')
      return
    }
    setError(null)
    m.mutate()
  }

  const verb = kind === 'rollback' ? 'Roll back to' : 'Roll out'
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      size="detail"
      title={`${verb} ${version} (${platformLabel[platform]})`}
      description={
        kind === 'rollback'
          ? 'PCs in the target go back to this version, using its signed rollback authorization.'
          : 'PCs in the target download, verify and install this version at their next check (about 15 minutes).'
      }
      footer={
        <>
          <Button onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button variant="primary" onClick={submit} loading={m.isPending} icon={kind === 'rollback' ? <RotateCcw /> : <Rocket />}>
            {kind === 'rollback' ? 'Start rollback' : 'Start rollout'}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        {staged ? (
          <div className="flex flex-col gap-2">
            <p className="text-sm text-muted">
              Safer in stages: start each one when the one before went well. Suggested now: <strong className="font-medium text-text">{STAGE_LABELS[stage]}</strong>.
            </p>
            <div className="flex flex-wrap gap-2" role="group" aria-label="Rollout stages">
              {([1, 2, 3] as RolloutStage[]).map((s) => (
                <Button key={s} size="sm" variant={target === stageTarget[s] ? 'primary' : 'secondary'} aria-pressed={target === stageTarget[s]} onClick={() => pickStage(s)}>
                  {STAGE_LABELS[s]}
                </Button>
              ))}
            </div>
          </div>
        ) : null}
        <Field label="Who gets it" help="Start with 2 or 3 test PCs, then one branch or room, then all devices.">
          {(p) => (
            <NativeSelect {...p} value={target} onChange={(e) => pickTarget(e.target.value as RolloutTarget)}>
              <option value="devices">Test PCs (pick devices)</option>
              <option value="branches">Branches</option>
              <option value="rooms">Rooms</option>
              <option value="all">{allTargetLabel(platform)}</option>
            </NativeSelect>
          )}
        </Field>

        {target === 'devices' ? (
          <div className="flex flex-col gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
              <Input
                aria-label="Find a device"
                placeholder="Find a device or room…"
                className="pl-8"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </div>
            <div className="max-h-64 overflow-y-auto rounded-md border border-border p-2" role="group" aria-label="Devices">
              {devices.length === 0 ? (
                <p className="px-1 py-2 text-sm text-muted">{platformDevices.length === 0 ? `No ${platformLabel[platform]} devices yet.` : 'No device matches.'}</p>
              ) : (
                <div className="flex flex-col gap-2">
                  {devices.map((d) => (
                    <Checkbox
                      key={d.device_id}
                      checked={ids.includes(d.device_id)}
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
            <p className="text-xs text-subtle">{ids.length === 0 ? 'Nothing picked yet' : `${ids.length} picked`}</p>
          </div>
        ) : null}

        {target === 'branches' ? (
          <div className="flex max-h-64 flex-col gap-2 overflow-y-auto rounded-md border border-border p-2" role="group" aria-label="Branches">
            {branches.map((b) => (
              <Checkbox key={b.id} checked={ids.includes(b.id)} onCheckedChange={(v) => toggle(b.id, v)} label={b.name} description={b.code} />
            ))}
          </div>
        ) : null}

        {target === 'rooms' ? (
          <div className="flex max-h-64 flex-col gap-3 overflow-y-auto rounded-md border border-border p-2" role="group" aria-label="Rooms">
            {branches.map((b) => (
              <div key={b.id} className="flex flex-col gap-2">
                <p className="text-xs font-medium uppercase tracking-[0.04em] text-muted">{b.name}</p>
                {b.rooms.map((r) => (
                  <Checkbox key={r.id} checked={ids.includes(r.id)} onCheckedChange={(v) => toggle(r.id, v)} label={r.name} description={r.code} />
                ))}
              </div>
            ))}
          </div>
        ) : null}

        {target !== 'devices' ? (
          <Field
            label="Share of these devices"
            help="A smaller share first is safer. You can widen it later; devices already chosen stay in."
          >
            {(p) => (
              <NativeSelect {...p} value={percent} onChange={(e) => setPercent(Number(e.target.value))}>
                {PERCENT_OPTIONS.map((n) => (
                  <option key={n} value={n}>
                    {n === 100 ? 'All of them (100%)' : `${n}%`}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
        ) : null}

        {needsStagesOk ? (
          <div className="flex flex-col gap-2 rounded-md border border-warn-dot bg-warn-soft px-3 py-2 text-sm text-warn">
            <p className="flex items-center gap-1.5">
              <AlertTriangle className="size-4 shrink-0" aria-hidden />
              This sends {version} to every PC at once, and this version hasn&apos;t been tried on {stage === 1 ? 'test PCs or a room' : 'a room'} yet.
            </p>
            <Checkbox checked={stagesOk} onCheckedChange={setStagesOk} label="Stages 1 and 2 went well (or I accept the risk)" />
          </div>
        ) : null}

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

function PercentDialog({ rollout, onOpenChange }: { rollout: AgentRollout; onOpenChange: (v: boolean) => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [percent, setPercent] = useState(rollout.percent)
  const m = useMutation({
    mutationFn: () => api.setAgentRolloutPercent(rollout.id, percent),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: QUERY_KEY })
      toast.success(`Rollout of ${rollout.version} now covers ${percent}%`)
      onOpenChange(false)
    },
    onError: (e) => toast.error(errorText(e)),
  })
  return (
    <Dialog
      open
      onOpenChange={onOpenChange}
      title={`Change the share of ${rollout.version}`}
      description={`Target: ${targetSummary({ ...rollout, percent: 100 })}. Devices already chosen stay in when you widen it.`}
      footer={
        <>
          <Button onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button variant="primary" onClick={() => m.mutate()} loading={m.isPending} disabled={percent === rollout.percent}>
            Save share
          </Button>
        </>
      }
    >
      <Field label="Share of these devices">
        {(p) => (
          <NativeSelect {...p} value={percent} onChange={(e) => setPercent(Number(e.target.value))}>
            {PERCENT_OPTIONS.map((n) => (
              <option key={n} value={n}>
                {n === 100 ? 'All of them (100%)' : `${n}%`}
              </option>
            ))}
          </NativeSelect>
        )}
      </Field>
    </Dialog>
  )
}

/** Linux devices: the Linux agent has its own versions (0.1.x) and is updated by its installer, never by a rollout. */
function LinuxDevicesCard({ devices, installer, latestLinux }: { devices: LinuxAgentDevice[]; installer: string | null; latestLinux: string | null }) {
  const hasRelease = latestLinux !== null
  const cols: Column<LinuxAgentDevice>[] = [
    {
      key: 'host',
      header: 'Device',
      sort: (d) => d.hostname,
      cell: (d) => (
        <PcName name={d.hostname} user={d.user_name}>
          <Link to={`/devices/${d.device_id}`} className="font-mono text-[12.5px] text-link hover:underline">
            {d.hostname}
          </Link>
        </PcName>
      ),
    },
    {
      key: 'where',
      header: 'Location',
      sort: (d) => `${d.branch_name ?? ''} ${d.room_name ?? ''}`,
      cell: (d) => <span className="text-muted">{locationLabel(d)}</span>,
      hideBelow: 'lg',
    },
    {
      key: 'current',
      header: 'Linux agent',
      mono: true,
      sort: (d) => d.current_version,
      cell: (d) => d.current_version ?? <span className="font-sans text-subtle">Not reported</span>,
    },
    {
      key: 'how',
      header: 'Updates',
      className: 'whitespace-normal',
      cell: (d) => <span className="block max-w-[420px] text-xs text-muted">{linuxAgentNote(d, installer, hasRelease)}</span>,
    },
  ]
  return (
    <CollapsibleSection
      id="devices-linux"
      title="Linux devices"
      count={devices.length}
      description={hasRelease ? `The Linux agent has its own versions (newest published: ${latestLinux}). Roll one out from Linux agent versions above; it only reaches Linux devices.` : `The Linux agent has its own versions${installer ? ` (newest Linux installer on the server: ${installer})` : ''}. The Windows versions and rollouts above don't apply to it.`}
    >
      <DataTable caption="Linux agent per device" rows={devices} columns={cols} rowKey={(d) => d.device_id} initialSort={{ key: 'host', dir: 'asc' }} />
    </CollapsibleSection>
  )
}

// ---------------------------------------------------------------------------------------------- page

export function AgentUpdatesPage() {
  const q = useAgentUpdates()
  const qc = useQueryClient()
  const toast = useToast()
  const [dialog, setDialog] = useState<{ version: string; platform: AgentPlatform; kind: RolloutKind } | null>(null)
  const [percentFor, setPercentFor] = useState<AgentRollout | null>(null)
  const [resetFor, setResetFor] = useState<AgentDevice | null>(null)
  const [stateFilter, setStateFilter] = useState<AgentDeviceState | ''>('')
  const [search, setSearch] = useState('')
  const [onlyOutdated, setOnlyOutdated] = useState(false)
  const [sortMode, setSortMode] = useState<DeviceSortMode>('status')
  // The old Signing tab is gone: ?tab=signing (older links) opens the Upload release dialog (requests 138, 145).
  const [params, setParams] = useSearchParams()
  const clearTabParam = () => {
    const p = new URLSearchParams(window.location.search)
    p.delete('tab')
    setParams(p, { replace: true })
  }
  const page = q.data

  const pause = useMutation({
    mutationFn: (r: AgentRollout) => (r.paused ? api.resumeAgentRollout(r.id) : api.pauseAgentRollout(r.id)),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: QUERY_KEY })
      toast.success(r.paused ? `Rollout of ${r.version} paused` : `Rollout of ${r.version} resumed`)
    },
    onError: (e) => toast.error(errorText(e)),
  })
  const reset = useMutation({
    mutationFn: (d: AgentDevice) => api.resetAgentIdentity(d.device_id),
    onSuccess: (_v, d) => {
      void qc.invalidateQueries({ queryKey: QUERY_KEY })
      toast.success(`Update identity of ${d.hostname} reset. Its next check is trusted.`)
      setResetFor(null)
    },
    onError: (e) => toast.error(errorText(e)),
  })

  const devices = useMemo(() => {
    const s = search.trim().toLowerCase()
    return (page?.devices ?? []).filter(
      (d) =>
        (!stateFilter || d.state === stateFilter) &&
        (!onlyOutdated || isOutdatedDevice(d, page?.latest_version ?? null)) &&
        (!s || d.hostname.toLowerCase().includes(s) || (d.user_name ?? '').toLowerCase().includes(s) || [d.branch_name, d.room_name].join(' ').toLowerCase().includes(s)),
    )
  }, [page, stateFilter, search, onlyOutdated])

  const latest = page?.latest_version ?? null
  const latestLinux = page?.latest_linux_version ?? null
  const latestOf = (v: { platform?: AgentPlatform }) => (page ? latestFor(page, platformOf(v)) : null)
  const t = page?.totals

  const versionCols: Column<AgentVersion>[] = [
    {
      key: 'version',
      header: 'Version',
      sort: (v) => v.version.split('.').map((n) => n.padStart(6, '0')).join('.'),
      cell: (v) => (
        <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="font-mono text-[12.5px] font-medium text-text">{v.version}</span>
          <PlatformBadge platform={v.platform} />
          {v.version === latestOf(v) ? <StatusBadge status={{ kind: 'info', label: 'Latest' }} /> : null}
          {v.demo ? <StatusBadge status={{ kind: 'unknown', label: 'Demo, no files' }} /> : null}
          {!v.demo && !v.files_present ? <StatusBadge status={{ kind: 'warn', label: 'Files missing' }} /> : null}
        </span>
      ),
    },
    { key: 'published', header: 'Published', sort: (v) => Date.parse(v.published_at), cell: (v) => <When ts={v.published_at} /> },
    {
      key: 'notes',
      header: 'Notes',
      // Takes the room the other columns leave; the full notes are on hover (title) and on click, tap or Enter.
      fill: true,
      className: 'min-w-38',
      cell: (v) => (v.notes ? <NotesCell version={v.version} notes={v.notes} /> : <span className="text-subtle">None</span>),
      hideBelow: 'lg',
    },
    {
      key: 'files',
      header: 'Files',
      align: 'right',
      sort: (v) => v.file_count,
      cell: (v) => (
        <span className="tabular-nums text-muted">
          {v.file_count} · {formatSize(v.package_size)}
        </span>
      ),
      hideBelow: 'md',
    },
    { key: 'on', header: 'Devices on it', align: 'right', sort: (v) => v.devices_on, cell: (v) => <span className="tabular-nums">{v.devices_on}</span> },
    {
      key: 'rollback',
      header: 'Rollback',
      // Whether PCs may be taken back to this version: only with a signed rollback authorization (never the newest).
      cell: (v) =>
        v.rollback_available ? (
          <Tooltip content={`Signed rollback valid until ${absoluteTime(v.rollback_expires_at)}`}>
            <span tabIndex={0} className="rounded-sm">
              <StatusBadge status={{ kind: 'ok', label: `Allowed until ${absoluteTime(v.rollback_expires_at).split(',')[0]}` }} />
            </span>
          </Tooltip>
        ) : v.version === latestOf(v) ? (
          DASH
        ) : (
          <span className="text-subtle" title="PCs can't be taken back to this version: it has no signed rollback authorization">
            No rollback
          </span>
        ),
      hideBelow: 'md',
    },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      align: 'right',
      cell: (v) => (
        <span className="inline-flex gap-1.5">
          {canRollBackTo(v, latest, latestLinux) ? (
            <Button size="sm" variant="danger" icon={<RotateCcw />} onClick={() => setDialog({ version: v.version, platform: platformOf(v), kind: 'rollback' })} aria-label={`Roll back to ${v.version}`}>
              Roll back
            </Button>
          ) : null}
          <Button
            size="sm"
            variant={v.version === latestOf(v) ? 'primary' : 'secondary'}
            icon={<Rocket />}
            onClick={() => setDialog({ version: v.version, platform: platformOf(v), kind: 'update' })}
            aria-label={`Roll out ${v.version}`}
          >
            Roll out
          </Button>
        </span>
      ),
    },
  ]

  const newestManual = newestManualIds(page?.rollouts ?? [])
  const rolloutCols: Column<AgentRollout>[] = [
    {
      key: 'version',
      header: 'Version',
      mono: true,
      sort: (r) => r.id,
      cell: (r) => (
        <span className="flex flex-col items-start gap-0.5">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="font-medium text-text">{r.version}</span>
            <PlatformBadge platform={r.platform} />
            {r.automatic ? <StatusBadge status={{ kind: 'info', label: 'Automatic' }} /> : null}
          </span>
          {/* Phones: the Kind column is hidden, a rollback still says so. */}
          {r.kind === 'rollback' ? (
            <span className="font-sans sm:hidden">
              <StatusBadge status={{ kind: 'warn', label: 'Rollback' }} />
            </span>
          ) : null}
        </span>
      ),
    },
    {
      key: 'kind',
      header: 'Kind',
      cell: (r) => (r.kind === 'rollback' ? <StatusBadge status={{ kind: 'warn', label: 'Rollback' }} /> : <span className="text-muted">Update</span>),
      hideBelow: 'sm',
    },
    {
      key: 'target',
      header: 'Target',
      className: 'max-w-[280px]',
      cell: (r) => (
        <span className="flex min-w-0 flex-col leading-tight">
          <span className="text-xs text-subtle">{targetLabel[r.target]}</span>
          {r.target === 'all' ? (
            <span>{r.platform === 'linux' ? allTargetLabel('linux') : 'All devices'}</span>
          ) : (
            <OverflowList
              items={r.target_labels.map((l, i) => ({ key: `${i}-${l}`, label: l }))}
              shown={2}
              noun={r.target === 'devices' ? ['device', 'devices'] : r.target === 'branches' ? ['branch', 'branches'] : ['room', 'rooms']}
              title={`Target of the ${r.version} rollout`}
              mono={r.target === 'devices'}
            />
          )}
        </span>
      ),
    },
    {
      key: 'share',
      header: 'Share',
      align: 'right',
      cell: (r) => <span className="tabular-nums">{r.target === 'devices' ? 'All picked' : `${r.percent}%`}</span>,
      hideBelow: 'md',
    },
    {
      key: 'progress',
      header: 'Progress',
      cell: (r) =>
        r.state === 'superseded' ? (
          <span className="text-subtle">A newer rollout decides</span>
        ) : (
          <span className="flex flex-col leading-tight">
            <span className="tabular-nums">
              {r.devices_updated} of {r.devices_governed} updated
              {r.devices_pending ? (
                <>
                  {' ('}
                  {r.devices_pending}{' '}
                  <Link to="/pending" className="font-medium text-link hover:underline">
                    waiting in Pending
                  </Link>
                  {')'}
                </>
              ) : null}
            </span>
            {r.devices_failed > 0 ? <span className="text-xs text-crit">{r.devices_failed} failed</span> : null}
          </span>
        ),
    },
    {
      key: 'status',
      header: 'Status',
      cell: (r) => {
        const s = rolloutStatus(r)
        return (
          <Tooltip content={s.help}>
            <span tabIndex={0} className="inline-flex rounded-sm">
              <StatusBadge status={s} />
            </span>
          </Tooltip>
        )
      },
    },
    {
      key: 'started',
      header: 'Started',
      sort: (r) => Date.parse(r.created_at),
      cell: (r) => (
        <span className="flex flex-col leading-tight">
          <When ts={r.created_at} />
          <span className="text-xs text-subtle">by {r.created_by || 'unknown'}</span>
        </span>
      ),
      hideBelow: 'lg',
    },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      align: 'right',
      cell: (r) =>
        r.automatic ? (
          // Paused, resumed and widened by Automatic updates (the card at the top), never row by row.
          <span className="text-xs text-subtle">In Automatic updates</span>
        ) : (
        <span className="inline-flex gap-1.5">
          {r.target !== 'devices' ? (
            <Button size="sm" icon={<SlidersHorizontal />} onClick={() => setPercentFor(r)} aria-label={`Change the share of the ${r.version} rollout`}>
              Share
            </Button>
          ) : null}
          {/* A finished or superseded rollout has nothing to pause (QA 2026-10-04). */}
          {canPauseRollout(r) ? (
            <Button
              size="sm"
              icon={r.paused ? <Play /> : <Pause />}
              onClick={() => pause.mutate(r)}
              loading={pause.isPending && pause.variables?.id === r.id}
              aria-label={`${r.paused ? 'Resume' : 'Pause'} the ${r.version} rollout`}
            >
              {r.paused ? 'Resume' : 'Pause'}
            </Button>
          ) : null}
          {/* Request 118 step B: the newest manual rollout of a version offers its next stage once it went well. */}
          {(() => {
            const offer = newestManual.has(r.id) ? nextStageOffer(r) : null
            if (!offer) return null
            return (
              <Tooltip content={offer.why}>
                <span className="inline-flex">
                  <Button
                    size="sm"
                    variant={offer.ready ? 'primary' : 'secondary'}
                    icon={<Rocket />}
                    disabled={!offer.ready}
                    onClick={() => setDialog({ version: r.version, platform: r.platform ?? 'windows', kind: 'update' })}
                    aria-label={`${offer.label} for ${r.version}. ${offer.why}`}
                  >
                    {offer.label}
                  </Button>
                </span>
              </Tooltip>
            )
          })()}
        </span>
      ),
    },
  ]

  const deviceCols: Column<AgentDevice>[] = [
    {
      key: 'host',
      header: 'Device',
      sort: (d) => d.hostname,
      cell: (d) => (
        <PcName name={d.hostname} user={d.user_name}>
          <Link to={`/devices/${d.device_id}`} className="font-mono text-[12.5px] text-link hover:underline">
            {d.hostname}
          </Link>
        </PcName>
      ),
    },
    {
      key: 'where',
      header: 'Location',
      sort: (d) => `${d.branch_name ?? ''} ${d.room_name ?? ''}`,
      cell: (d) => <span className="text-muted">{locationLabel(d)}</span>,
      hideBelow: 'lg',
    },
    {
      key: 'current',
      header: 'Installed',
      mono: true,
      sort: (d) => helperVersionSortKey(d.current_version),
      cell: (d) =>
        d.current_version ? (
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            {d.current_version}
            {isOutdatedDevice(d, latest) ? <StatusBadge status={{ kind: 'warn', label: 'Outdated' }} /> : null}
          </span>
        ) : (
          <span className="font-sans text-subtle">Not reported</span>
        ),
    },
    {
      key: 'target',
      header: 'Target',
      mono: true,
      sort: (d) => d.target_version,
      cell: (d) => d.target_version ?? <span className="font-sans text-subtle">None</span>,
      hideBelow: 'md',
    },
    {
      key: 'state',
      header: 'Status',
      sort: (d) => STATE_ORDER.indexOf(d.state),
      className: 'whitespace-normal',
      cell: (d) => {
        // A waiting trading PC during market hours says why it doesn't update yet.
        const hint = notCheckingInHint(d) ?? d.hold ?? null
        return (
          <span className="flex flex-col items-start gap-0.5">
            <StateBadge d={d} />
            {hint ? <span className="max-w-[340px] text-xs text-muted">{hint}</span> : null}
          </span>
        )
      },
    },
    { key: 'check', header: 'Last check', sort: (d) => (d.last_check_at ? Date.parse(d.last_check_at) : null), cell: (d) => <When ts={d.last_check_at} />, hideBelow: 'md' },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      align: 'right',
      cell: (d) =>
        d.state === 'identity_mismatch' ? (
          <Button size="sm" variant="danger" icon={<UserRoundX />} onClick={() => setResetFor(d)} aria-label={`Reset the update identity of ${d.hostname}`}>
            Reset identity
          </Button>
        ) : null,
    },
  ]

  if (q.isError && !page)
    return (
      <div className="mx-auto max-w-[1600px]">
        <PageHeader title="Agent updates" />
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      </div>
    )

  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-5">
      <PageHeader
        title="Agent updates"
        description="Signed updates for the Orbit agent on every PC and server. Roll out to test PCs first, then a branch, then everyone."
        actions={
          <>
            <Freshness asOf={page?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            <ExportButton page="agent-updates" params={{ q: search.trim() || undefined, state: stateFilter || undefined }} />
          </>
        }
      />

      <div className="flex flex-col gap-5">
        {/* One state per tile: "not checking in" and "no update planned" are different things. */}
        <Card className="overflow-hidden"><div className="-mb-px -mr-px grid grid-cols-2 xl:grid-cols-5">
          <StatTile flat label="Up to date" value={t?.updated} of={t?.devices} loading={q.isLoading} icon={<ShieldCheck />} />
          <StatTile flat label="Waiting or installing" value={t?.pending} loading={q.isLoading} />
          <StatTile flat label="Failed or refused" value={t?.failed} loading={q.isLoading} />
          <StatTile flat label="Not checking in" value={t?.not_checking_in} loading={q.isLoading} />
          <StatTile flat label="No update planned" value={t?.no_rollout} loading={q.isLoading} />
        </div></Card>

        {page ? <AutomaticUpdatesCard page={page} /> : null}

        <ReleasesCard openUpload={params.get('tab') === 'signing'} onUploadClosed={clearTabParam} />

        {(['windows', 'linux'] as const).map((pf) => {
          const rows = (page?.versions ?? []).filter((v) => platformOf(v) === pf)
          return (
            <CollapsibleSection
              key={`versions-${pf}`}
              id={`versions-${pf}`}
              title={pf === 'windows' ? 'Windows PC Helper versions' : 'Linux agent versions'}
              description={
                pf === 'windows'
                  ? 'Built and signed on the Orbit PC (Upload release, or Publish-OrbitAgentUpdate.ps1). A version never changes after it is published.'
                  : 'The Linux agent has its own versions. A rollout of one reaches only Linux devices.'
              }
              count={rows.length}
            >
              <DataTable
                caption={pf === 'windows' ? 'Published agent versions' : 'Published Linux agent versions'}
                rows={page ? rows : undefined}
                loading={q.isLoading}
                columns={versionCols}
                rowKey={(v) => v.id}
                initialSort={{ key: 'version', dir: 'desc' }}
                empty={
                  <EmptyState title={pf === 'windows' ? 'No versions published yet' : 'No Linux agent versions published yet'}>
                    {pf === 'windows' ? 'Use Upload release above, then roll the version out.' : 'Upload a Linux release with Upload release above.'}
                  </EmptyState>
                }
              />
            </CollapsibleSection>
          )
        })}

        {(['windows', 'linux'] as const).map((pf) => {
          const rows = (page?.rollouts ?? []).filter((r) => (r.platform ?? 'windows') === pf)
          return (
            <CollapsibleSection
              key={`rollouts-${pf}`}
              id={`rollouts-${pf}`}
              title={pf === 'windows' ? 'Windows rollouts' : 'Linux rollouts'}
              description="The newest rollout that includes a device decides its version (an automatic one counts from when it started). Pause stops new installs; PCs keep what they have."
              count={rows.length}
              defaultOpen={pf === 'windows' || rows.length > 0}
              attention={rows.some((r) => r.devices_failed > 0)}
            >
              <DataTable
                caption={pf === 'windows' ? 'Agent rollouts' : 'Linux agent rollouts'}
                rows={page ? rows : undefined}
                loading={q.isLoading}
                columns={rolloutCols}
                rowKey={(r) => r.id}
                initialSort={{ key: 'version', dir: 'desc' }}
                empty={<EmptyState title="No rollouts yet">{pf === 'windows' ? 'Pick a version above and roll it out to 2 or 3 test PCs first.' : 'Roll out a Linux agent version above.'}</EmptyState>}
              />
            </CollapsibleSection>
          )
        })}

        <CollapsibleSection
          id="devices-windows"
          title="Windows devices"
          description="Every PC and server with the Orbit agent. PCs check every 15 minutes."
          count={page?.devices.length}
          attention={(t?.failed ?? 0) > 0}
        >
          <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
            <div className="relative min-w-[200px] max-w-sm flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
              <Input aria-label="Find a device" placeholder="Device, branch or room…" className="pl-8" value={search} onChange={(e) => setSearch(e.target.value)} />
            </div>
            <div className="w-52">
              <NativeSelect aria-label="Filter by status" value={stateFilter} onChange={(e) => setStateFilter(e.target.value as AgentDeviceState | '')}>
                <option value="">All statuses</option>
                {STATE_ORDER.map((s) => (
                  <option key={s} value={s}>
                    {agentStateStatus[s].label}
                  </option>
                ))}
              </NativeSelect>
            </div>
            <div className="w-60">
              <NativeSelect aria-label="Sort devices" value={sortMode} onChange={(e) => setSortMode(e.target.value as DeviceSortMode)}>
                {DEVICE_SORT_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </NativeSelect>
            </div>
            <Checkbox checked={onlyOutdated} onCheckedChange={setOnlyOutdated} label="Only outdated" />
            <span className="ml-auto text-xs text-subtle">{page ? `${devices.length} of ${page.devices.length} devices` : null}</span>
          </div>
          {t?.no_agent_version ? (
            <p className="flex items-start gap-2 border-b border-border px-3 py-2 text-sm text-muted">
              <AlertTriangle className="mt-0.5 size-4 shrink-0 text-subtle" aria-hidden />
              {t.no_agent_version === 1
                ? '1 approved device has never reported an Orbit agent, so it is not listed here. If it is not a PC or server with the agent (for example the Orbit server itself), retire it on its device page.'
                : `${t.no_agent_version} approved devices have never reported an Orbit agent, so they are not listed here. Retire any that are not PCs or servers with the agent.`}
            </p>
          ) : null}
          <DataTable
            caption="Agent update status per device"
            rows={page ? devices : undefined}
            loading={q.isLoading}
            columns={deviceCols}
            rowKey={(d) => d.device_id}
            key={sortMode}
            initialSort={DEVICE_SORT_OPTIONS.find((o) => o.value === sortMode)?.sort}
            empty={<EmptyState title="No devices found">{stateFilter || search || onlyOutdated ? 'Clear the filter to see every device.' : 'Devices appear once the Orbit agent reports.'}</EmptyState>}
          />
        </CollapsibleSection>

        {page?.linux_devices?.length ? <LinuxDevicesCard devices={page.linux_devices} installer={page.linux_installer_version ?? null} latestLinux={latestLinux} /> : null}
      </div>

      {dialog && page ? (
        <RolloutDialog
          key={`${dialog.kind}-${dialog.platform}-${dialog.version}`}
          open
          onOpenChange={(v) => !v && setDialog(null)}
          version={dialog.version}
          platform={dialog.platform}
          kind={dialog.kind}
          page={page}
        />
      ) : null}
      {percentFor ? <PercentDialog rollout={percentFor} onOpenChange={(v) => !v && setPercentFor(null)} /> : null}
      <ConfirmDialog
        open={resetFor !== null}
        onOpenChange={(v) => !v && setResetFor(null)}
        title={`Reset the update identity of ${resetFor?.hostname ?? ''}?`}
        body="The next PC that checks in with this device key is trusted. Do this only after you reinstalled the agent on this PC yourself."
        confirmLabel="Reset identity"
        loading={reset.isPending}
        onConfirm={() => resetFor && reset.mutate(resetFor)}
      />
    </div>
  )
}

