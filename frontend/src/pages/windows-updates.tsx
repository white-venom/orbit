// Control → Windows updates (Phase 2b step L): install the pending Windows updates on the PCs you pick, as a job with
// a result per PC. Trading PCs are refused while the market is open (a super admin can force it); Windows never
// restarts on its own from here: "Restart after install" makes a restart job that follows the power rules.
// Right: updates.install (the restart also needs power.control); "Confirm it's you" before it runs.
import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Clock, Download, Landmark, RefreshCw, Search, ShieldCheck } from 'lucide-react'
import { absoluteTime, daysAgo } from '@/lib/format'
import { jobPath, linkStateText } from '@/lib/jobs'
import { deviceTypeLabel } from '@/lib/status'
import {
  filterUpdateDevices,
  getWindowsUpdates,
  marketText,
  runSummary,
  runWindowsUpdates,
  SCOPE_LABEL,
  updateStateView,
  type UpdateDevice,
  type UpdateScope,
} from '@/lib/windows-updates'
import { PcUserLine } from '@/components/pc-name'
import { Button } from '@/components/ui/button'
import { Card, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Banner, EmptyState, ErrorState, Freshness, PageHeader } from '@/components/ui/feedback'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { StatTile } from '@/components/ui/stat-tile'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { ExportButton } from '@/components/export/export-button'

function note(d: UpdateDevice): string | null {
  if (!d.linked) return 'No remote-control link yet'
  if (d.refusal) return d.refusal
  // Which link is off: the remote-control link (PC on) or the PC itself (lib/jobs.ts).
  if (d.online === false) return linkStateText(d, 'runs when it comes back (within 24 hours)')
  if (d.trading) return 'Trading PC'
  return null
}

export function WindowsUpdatesPage() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const toast = useToast()
  const q = useQuery({ queryKey: ['windows-updates'], queryFn: getWindowsUpdates, refetchInterval: 60_000 })
  const data = q.data
  const [branchId, setBranchId] = useState<number | null>(null)
  const [roomId, setRoomId] = useState<number | null>(null)
  const [search, setSearch] = useState('')
  const [onlyPending, setOnlyPending] = useState(true)
  const [chosen, setChosen] = useState<number[]>([])
  const [scope, setScope] = useState<UpdateScope>('all')
  const [restartAfter, setRestartAfter] = useState(false)
  const [force, setForce] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const items = useMemo(() => data?.items ?? [], [data])
  const branches = useMemo(() => {
    const m = new Map<number, string>()
    for (const d of items) if (d.branch_id !== null && d.branch_name) m.set(d.branch_id, d.branch_name)
    return [...m.entries()].sort((a, b) => a[1].localeCompare(b[1]))
  }, [items])
  const rooms = useMemo(() => {
    const m = new Map<number, string>()
    for (const d of items)
      if (d.room_id !== null && d.room_name && (branchId === null || d.branch_id === branchId))
        m.set(d.room_id, branchId === null ? `${d.branch_name} → ${d.room_name}` : d.room_name)
    return [...m.entries()].sort((a, b) => a[1].localeCompare(b[1]))
  }, [items, branchId])
  const shown = useMemo(
    () => filterUpdateDevices(items, { branchId, roomId, search, onlyPending }),
    [items, branchId, roomId, search, onlyPending],
  )
  const selected = new Set(chosen)
  const selectable = shown.filter((d) => d.linked)
  const picked = items.filter((d) => selected.has(d.id))
  const refused = picked.filter((d) => d.refusal).length
  const market = data ? marketText(data.market) : null

  const toggle = (id: number, on: boolean) => setChosen((c) => (on ? [...new Set([...c, id])] : c.filter((x) => x !== id)))

  const run = useMutation({
    mutationFn: () => runWindowsUpdates({ device_ids: chosen, scope, restart_after: restartAfter, force }),
    onSuccess: (job) => {
      void qc.invalidateQueries({ queryKey: ['jobs'] })
      toast.success(`Windows updates queued on ${job.counts.total} ${job.counts.total === 1 ? 'device' : 'devices'}`)
      navigate(jobPath(job.id))
    },
    onError: (e) => setError(e instanceof Error ? e.message : 'Something went wrong'),
  })

  function submit() {
    setError(null)
    if (chosen.length === 0) {
      setError('Pick at least one PC')
      return
    }
    run.mutate()
  }

  const cols: Column<UpdateDevice>[] = [
    {
      key: 'pick',
      header: <span className="sr-only">Pick</span>,
      cell: (d) => (
        <Checkbox
          checked={selected.has(d.id)}
          disabled={!d.linked}
          onCheckedChange={(v) => toggle(d.id, v)}
          label={<span className="sr-only">Pick {d.hostname}</span>}
        />
      ),
    },
    {
      key: 'host',
      header: 'Device',
      sort: (d) => d.hostname,
      cell: (d) => (
        <span className="flex flex-col">
          <span className="font-mono text-[12.5px] font-medium text-text">{d.hostname}</span>
          <PcUserLine user={d.user_name} />
          <span className="text-xs text-subtle">
            {d.alias ? `${d.alias} · ` : ''}
            {deviceTypeLabel[d.type] ?? d.type}
          </span>
        </span>
      ),
    },
    {
      key: 'where',
      header: 'Branch → Room',
      hideBelow: 'md',
      sort: (d) => `${d.branch_name ?? ''} ${d.room_name ?? ''}`,
      cell: (d) => <span className="text-muted">{d.branch_name ? `${d.branch_name}${d.room_name ? ` → ${d.room_name}` : ''}` : 'No room yet'}</span>,
    },
    { key: 'pending', header: 'Pending', align: 'right', sortDescFirst: true, sort: (d) => d.pending, cell: (d) => d.pending ?? '—' },
    {
      key: 'last',
      header: 'Last installed',
      hideBelow: 'lg',
      sort: (d) => d.last_installed_at,
      cell: (d) =>
        d.last_installed_at ? (
          <Tooltip content={absoluteTime(d.last_installed_at)}>
            <span className="text-muted">{daysAgo(d.last_installed_at)}</span>
          </Tooltip>
        ) : (
          <span className="text-subtle">Not known</span>
        ),
    },
    { key: 'state', header: 'Status', sort: (d) => d.state, cell: (d) => <StatusBadge status={updateStateView[d.state]} /> },
    {
      key: 'note',
      header: 'Note',
      hideBelow: 'md',
      className: 'whitespace-normal',
      cell: (d) => {
        const n = note(d)
        return n ? <span className={d.refusal ? 'text-warn' : 'text-subtle'}>{n}</span> : null
      },
    },
  ]

  const t = data?.totals
  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Windows updates"
        description="Install the pending Windows updates on PCs. Each PC's result is on the Jobs page; Windows never restarts by itself from here."
        actions={
          <>
            <Freshness asOf={data?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            <ExportButton
              page="windows-updates"
              params={{ branch: branchId, room: roomId, search, pending: onlyPending ? '1' : '0' }}
            />
          </>
        }
      />

      {q.isError && !data ? (
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      ) : (
        <div className="flex flex-col gap-4">
          {market && data?.guard ? (
            <Banner kind="warn" icon={<Landmark />} title={market}>
              Trading PCs and servers are refused until the market closes
              {data.can_force ? ', unless you force it below.' : '. A super admin can force it.'}
            </Banner>
          ) : null}

          <Card className="overflow-hidden">
            <div className="-mb-px -mr-px grid grid-cols-2 xl:grid-cols-4">
              <StatTile flat label="Updates pending" icon={<Download />} loading={!t} value={t ? t.pending + t.overdue : undefined} of={items.length} />
              <StatTile flat label="Overdue (10+ or 30 days)" icon={<Clock />} loading={!t} value={t?.overdue} of={items.length} />
              <StatTile flat label="Up to date" icon={<ShieldCheck />} loading={!t} value={t?.up_to_date} of={items.length} />
              <StatTile flat label="Not reported" icon={<RefreshCw />} loading={!t} value={t?.unknown} of={items.length} />
            </div>
          </Card>

          <Card>
            <CardHeader title="PCs and servers" description="From each PC's last Windows Update scan (the agent checks every 5 minutes)." />
            <div className="grid grid-cols-1 gap-4 px-4 pb-3 pt-4 sm:grid-cols-2 xl:grid-cols-4">
              <Field label="Branch">
                {(p) => (
                  <NativeSelect
                    {...p}
                    value={branchId ?? ''}
                    onChange={(e) => {
                      setBranchId(e.target.value ? Number(e.target.value) : null)
                      setRoomId(null)
                    }}
                  >
                    <option value="">All branches</option>
                    {branches.map(([id, name]) => (
                      <option key={id} value={id}>
                        {name}
                      </option>
                    ))}
                  </NativeSelect>
                )}
              </Field>
              <Field label="Room">
                {(p) => (
                  <NativeSelect {...p} value={roomId ?? ''} onChange={(e) => setRoomId(e.target.value ? Number(e.target.value) : null)}>
                    <option value="">All rooms</option>
                    {rooms.map(([id, name]) => (
                      <option key={id} value={id}>
                        {name}
                      </option>
                    ))}
                  </NativeSelect>
                )}
              </Field>
              <Field label="Find by name">
                {(p) => (
                  <div className="relative">
                    <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
                    <Input {...p} className="pl-8" placeholder="Device, alias or room" value={search} onChange={(e) => setSearch(e.target.value)} />
                  </div>
                )}
              </Field>
              <div className="flex items-end pb-1.5">
                <Checkbox checked={onlyPending} onCheckedChange={setOnlyPending} label="Only PCs with pending updates" />
              </div>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 pb-2">
              <p className="text-sm text-muted">
                {q.isLoading ? 'Loading…' : `${shown.length} of ${items.length} shown · ${chosen.length} picked`}
              </p>
              <div className="flex gap-2">
                <Button size="sm" onClick={() => setChosen((c) => [...new Set([...c, ...selectable.map((d) => d.id)])])} disabled={selectable.length === 0}>
                  Pick all shown
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setChosen([])} disabled={chosen.length === 0}>
                  Clear
                </Button>
              </div>
            </div>
            <DataTable
              caption="PCs and their Windows updates"
              rows={shown}
              loading={q.isLoading}
              columns={cols}
              rowKey={(d) => d.id}
              initialSort={{ key: 'pending', dir: 'desc' }}
              empty={
                <EmptyState icon={<ShieldCheck />} title={onlyPending ? 'No PCs with pending updates' : 'No PCs match'}>
                  {onlyPending ? 'Clear "Only PCs with pending updates" to pick any PC.' : 'Try other filters.'}
                </EmptyState>
              }
            />
          </Card>

          <Card>
            <CardHeader title="Install" />
            <div className="flex flex-col gap-4 px-4 pb-4 pt-4">
              <Field label="Which updates" className="max-w-md" help="Feature upgrades (a new Windows version) and drivers are never installed from here.">
                {(p) => (
                  <NativeSelect {...p} value={scope} onChange={(e) => setScope(e.target.value as UpdateScope)}>
                    <option value="all">{SCOPE_LABEL.all}</option>
                    <option value="security">{SCOPE_LABEL.security}</option>
                  </NativeSelect>
                )}
              </Field>
              {data?.can_restart ? (
                <Checkbox
                  checked={restartAfter}
                  onCheckedChange={setRestartAfter}
                  label="Restart after install, where Windows needs it"
                  description="A restart job with the usual warning to the user. The power rules apply: never on PCs marked never switch off, RDP servers with users, or trading PCs in market hours."
                />
              ) : (
                <p className="text-sm text-subtle">Restarting after the install needs the right to restart PCs. Updates that need a restart finish at the next restart.</p>
              )}
              {data?.can_force && data.market.open && data.guard ? (
                <Checkbox
                  checked={force}
                  onCheckedChange={setForce}
                  label="Install on trading PCs even though the market is open"
                  description="Super admins only. Installing can slow a dealer's PC for a while."
                />
              ) : null}
              <p className="text-sm text-muted" aria-live="polite">
                {runSummary({ count: chosen.length, scope, restartAfter, refused, force })}
              </p>
              <div className="flex flex-wrap items-center justify-end gap-3">
                <Button variant="primary" icon={<Download />} onClick={submit} loading={run.isPending}>
                  {chosen.length ? `Install updates on ${chosen.length} ${chosen.length === 1 ? 'PC' : 'PCs'}` : 'Install updates'}
                </Button>
              </div>
              {error ? (
                <p role="alert" className="text-sm text-crit">
                  {error}
                </p>
              ) : null}
            </div>
          </Card>
        </div>
      )}
    </div>
  )
}
