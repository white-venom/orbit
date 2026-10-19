// Admin → Install / update PC Helper (request 100): one screen for many PCs.
// 1. PCs with Orbit: all with an older PC Helper, "older than version X", or picked PCs → one rollout to exactly those
//    PCs (the signed updater, no password; online PCs are told to check at once, trading PCs wait for the close),
//    then each PC's progress here.
// 2. New PCs: Install by IP through an Orbit PC on their network (admin password typed once per run, never stored).
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, Rocket, Search } from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { agentStateStatus, locationLabel, type AgentDevice } from '@/lib/agent-updates'
import { bulkTargets, MANY_PCS, progressCounts, runningVersions, type PickMode } from '@/lib/bulk-helper'
import { Button } from '@/components/ui/button'
import { Card, CardHeader } from '@/components/ui/card'
import { EmptyState, ErrorState, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { StatusText } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'
import { PcName } from '@/components/pc-name'
import { PushInstallWay } from './push-install-dialog'

const MODES: { value: PickMode; label: string }[] = [
  { value: 'outdated', label: 'Every PC with an older PC Helper' },
  { value: 'older_than', label: 'PCs older than a version' },
  { value: 'picked', label: 'PCs I pick' },
]

interface Started {
  version: string
  ids: number[]
}

export function PcHelperInstallPage() {
  const qc = useQueryClient()
  const toast = useToast()
  const [started, setStarted] = useState<Started | null>(null)
  const q = useQuery({ queryKey: ['agent-updates'], queryFn: api.agentUpdates, refetchInterval: started ? 15_000 : false, staleTime: 10_000 })
  const page = q.data
  const latest = page?.latest_version ?? null
  const [mode, setMode] = useState<PickMode>('outdated')
  const [olderThan, setOlderThan] = useState<string>('')
  const [picked, setPicked] = useState<number[]>([])
  const [search, setSearch] = useState('')
  const [manyOk, setManyOk] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const devices = useMemo(() => page?.devices ?? [], [page])
  const versions = useMemo(() => runningVersions(devices), [devices])
  const targets = useMemo(() => bulkTargets(devices, mode, latest, olderThan || null, picked), [devices, mode, latest, olderThan, picked])
  const pickable = useMemo(() => {
    const s = search.trim().toLowerCase()
    return devices
      .filter((d) => !s || d.hostname.toLowerCase().includes(s) || (d.user_name ?? '').toLowerCase().includes(s) || (d.room_name ?? '').toLowerCase().includes(s))
      .slice()
      .sort((a, b) => a.hostname.localeCompare(b.hostname))
  }, [devices, search])
  const needsTick = targets.length > MANY_PCS

  const start = useMutation({
    mutationFn: () =>
      api.createAgentRollout({ version: latest ?? '', platform: 'windows', kind: 'update', target: 'devices', target_ids: targets.map((d) => d.device_id), percent: 100 }),
    onSuccess: () => {
      setStarted({ version: latest ?? '', ids: targets.map((d) => d.device_id) })
      toast.success(`PC Helper ${latest} is going to ${targets.length} ${targets.length === 1 ? 'PC' : 'PCs'}`)
      void qc.invalidateQueries({ queryKey: ['agent-updates'] })
    },
    onError: (e) => setError(e instanceof ApiError || e instanceof Error ? e.message : 'Could not start the update'),
  })

  const submit = () => {
    if (targets.length === 0) return setError('No PC to update with this choice')
    if (needsTick && !manyOk) return setError(`Tick "I tried it on a few PCs first" to update ${targets.length} PCs at once`)
    setError(null)
    start.mutate()
  }

  const tracked: AgentDevice[] = started ? devices.filter((d) => started.ids.includes(d.device_id)) : []
  const counts = progressCounts(tracked)

  return (
    <div className="mx-auto max-w-[1200px]">
      <PageHeader
        title="Install / update PC Helper"
        description="Bring many PCs to the newest PC Helper at once, or install it on PCs that don't have Orbit yet."
        actions={
          <Link to="/admin/agent-updates" className="text-sm font-medium text-link hover:underline max-sm:min-h-11">
            Agent updates
          </Link>
        }
      />
      <div className="flex flex-col gap-5">
        <Card>
          <CardHeader
            title="PCs that have Orbit"
            description={latest ? `Update them to the newest release, ${latest}, through the signed updater. No password needed.` : undefined}
          />
          {q.isError && !page ? (
            <ErrorState error={q.error} onRetry={() => void q.refetch()} />
          ) : !page ? (
            <div className="p-4">
              <Skeleton className="h-24 w-full" />
            </div>
          ) : !latest ? (
            <EmptyState icon={<Rocket />} title="No PC Helper release yet">
              Upload a signed release under Agent updates first.
            </EmptyState>
          ) : (
            <div className="flex flex-col gap-4 p-4">
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <Field label="Which PCs">
                  {(p) => (
                    <NativeSelect
                      {...p}
                      value={mode}
                      onChange={(e) => {
                        setMode(e.target.value as PickMode)
                        setError(null)
                      }}
                    >
                      {MODES.map((m) => (
                        <option key={m.value} value={m.value}>
                          {m.label}
                        </option>
                      ))}
                    </NativeSelect>
                  )}
                </Field>
                {mode === 'older_than' ? (
                  <Field label="Older than" help="The versions the PCs run now.">
                    {(p) => (
                      <NativeSelect {...p} value={olderThan} onChange={(e) => setOlderThan(e.target.value)}>
                        <option value="">Pick a version</option>
                        {versions.map((v) => (
                          <option key={v} value={v}>
                            {v}
                          </option>
                        ))}
                      </NativeSelect>
                    )}
                  </Field>
                ) : null}
              </div>

              {mode === 'picked' ? (
                <div className="flex flex-col gap-2">
                  <div className="relative">
                    <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
                    <Input className="pl-8" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Find a PC, user or room" aria-label="Find a PC, user or room" />
                  </div>
                  <div className="max-h-72 overflow-y-auto rounded-md border border-border p-2" role="group" aria-label="PCs">
                    <div className="flex flex-col gap-2">
                      {pickable.map((d) => (
                        <Checkbox
                          key={d.device_id}
                          checked={picked.includes(d.device_id)}
                          onCheckedChange={(v) => setPicked((xs) => (v ? [...new Set([...xs, d.device_id])] : xs.filter((x) => x !== d.device_id)))}
                          label={
                            <PcName name={d.hostname} user={d.user_name}>
                              <span className="font-mono text-[12.5px]">{d.hostname}</span>
                            </PcName>
                          }
                          description={`${locationLabel(d)} · PC Helper ${d.current_version ?? 'unknown'}`}
                        />
                      ))}
                    </div>
                  </div>
                </div>
              ) : null}

              <div className="rounded-md border border-border">
                <p className="border-b border-border px-3 py-2 text-sm">
                  {targets.length === 0 ? 'No PC to update with this choice' : `${targets.length} ${targets.length === 1 ? 'PC' : 'PCs'} will get ${latest}`}
                </p>
                {targets.length ? (
                  <ul tabIndex={0} aria-label="PCs that will be updated" className="max-h-56 divide-y divide-border overflow-y-auto text-sm">
                    {targets.map((d) => (
                      <li key={d.device_id} className="flex flex-wrap items-center gap-x-3 px-3 py-1.5">
                        <span className="font-mono text-[12.5px]">{d.hostname}</span>
                        <span className="text-muted">{locationLabel(d)}</span>
                        <span className="ml-auto font-mono text-xs text-subtle">{d.current_version ?? '—'} → {latest}</span>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>

              {needsTick ? (
                <div className="flex flex-col gap-2 rounded-md border border-warn-dot bg-warn-soft px-3 py-2 text-sm text-warn">
                  <p className="flex items-center gap-1.5">
                    <AlertTriangle className="size-4 shrink-0" aria-hidden />
                    That is many PCs at once. Safer: a few test PCs first, then one room (Agent updates suggests the stages).
                  </p>
                  <Checkbox checked={manyOk} onCheckedChange={setManyOk} label="I tried it on a few PCs first (or I accept the risk)" />
                </div>
              ) : null}
              <p className="text-xs text-subtle">
                Online PCs start within a minute or two; PCs that are off update when they come back. Trading PCs wait for the
                market close.
              </p>
              {error ? (
                <p role="alert" className="flex items-center gap-1.5 text-sm text-crit">
                  <AlertTriangle className="size-4 shrink-0" aria-hidden />
                  {error}
                </p>
              ) : null}
              <div>
                <Button variant="primary" icon={<Rocket />} loading={start.isPending} disabled={targets.length === 0} onClick={submit}>
                  Update {targets.length || ''} {targets.length === 1 ? 'PC' : 'PCs'}
                </Button>
              </div>
            </div>
          )}
        </Card>

        {started ? (
          <Card>
            <CardHeader
              title={`Progress: PC Helper ${started.version}`}
              description={`${counts.updated} updated · ${counts.working} installing · ${counts.waiting} waiting · ${counts.failed} failed (refreshes every 15 seconds)`}
            />
            {counts.updated === tracked.length && tracked.length > 0 ? (
              <p className="flex items-center gap-2 px-4 pt-3 text-sm text-ok">
                <CheckCircle2 className="size-4" aria-hidden />
                Every PC runs {started.version} now.
              </p>
            ) : null}
            <ul className="divide-y divide-border text-sm">
              {tracked.map((d) => {
                const s = agentStateStatus[d.state]
                return (
                  <li key={d.device_id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2">
                    <Link to={`/devices/${d.device_id}`} className="font-mono text-[12.5px] text-link hover:underline">
                      {d.hostname}
                    </Link>
                    <StatusText status={s} />
                    <span className="min-w-0 flex-1 text-xs text-muted [overflow-wrap:anywhere]">{d.error ?? d.hold ?? s.help}</span>
                  </li>
                )
              })}
            </ul>
          </Card>
        ) : null}

        <Card>
          <CardHeader title="PCs without Orbit" description="Install PC Helper by IP address, from an Orbit PC on their network." />
          <div className="p-4">
            <PushInstallWay />
          </div>
        </Card>
      </div>
    </div>
  )
}
