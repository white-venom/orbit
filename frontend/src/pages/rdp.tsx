import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Search } from 'lucide-react'
import { useRdpHistory, useRdpServers, useRdpSessions, useTree } from '@/lib/queries'
import { formatPct } from '@/lib/format'
import { deviceTypeLabel, onlineStatus, sessionStatus } from '@/lib/status'
import { matchesServesFilter } from '@/lib/serves'
import { cn } from '@/lib/utils'
import { formatShare, stackSegments, stackTotal, type StackSegment } from '@/lib/users'
import { countByType, hostKindsText, NO_RDP_HOSTS } from '@/lib/rdp-hosts'
import type { RdpServer, SessionState } from '@/lib/types'
import { Card, CardHeader } from '@/components/ui/card'
import { ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Input, NativeSelect } from '@/components/ui/form'
import { StatusDot } from '@/components/ui/status'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tooltip } from '@/components/ui/tooltip'
import { ExportButton } from '@/components/export/export-button'
import { SessionsTable } from './device-detail'

const SESSION_STATES: SessionState[] = ['active', 'idle', 'disconnected']

/** One stacked bar: each top user in a fixed chart colour, then the rest of the machine's use (system,
 *  services, other users' overhead) in neutral grey, then free space. */
function StackBar({ label, segs, machine }: { label: string; segs: StackSegment[]; machine: number | null }) {
  const users = stackTotal(segs)
  const rest = machine !== null ? Math.max(0, Math.min(100, machine) - users) : 0
  const summary = `${label} ${formatPct(machine)}: ${segs.map((x) => `${x.label} ${formatShare(x.value)}`).join(', ') || 'no user load'}`
  return (
    <div className="flex items-center gap-1.5">
      <span className="w-7 shrink-0 text-xs text-subtle">{label}</span>
      <div role="img" aria-label={summary} className="flex h-2 min-w-0 flex-1 overflow-hidden rounded-sm bg-surface-3">
        {segs.map((x) => (
          <span
            key={x.key}
            className="h-full shrink-0 border-r border-surface last:border-r-0"
            style={{ width: `${x.value}%`, backgroundColor: `var(--chart-${x.slot})` }}
          />
        ))}
        {rest > 0 ? <span className="h-full shrink-0 bg-border-strong" style={{ width: `${rest}%` }} /> : null}
      </div>
    </div>
  )
}

function LoadLegend({ s, cpu, ram, cpuMeasured }: { s: RdpServer; cpu: StackSegment[]; ram: StackSegment[]; cpuMeasured: boolean }) {
  const byKey = new Map(ram.map((x) => [x.key, x]))
  const rows = [...cpu, ...ram.filter((x) => !cpu.some((c) => c.key === x.key))]
  return (
    <div className="flex min-w-52 flex-col gap-1.5">
      <p className="font-medium">Load by user on {s.hostname}</p>
      <ul className="flex flex-col gap-1">
        {rows.map((x) => (
          <li key={x.key} className="flex items-center gap-2">
            <span className="size-2.5 shrink-0 rounded-sm" style={{ backgroundColor: `var(--chart-${x.slot})` }} aria-hidden />
            <span className="min-w-0 flex-1 truncate">{x.label}</span>
            <span className="text-muted">
              CPU {cpuMeasured ? formatShare(cpu.find((c) => c.key === x.key)?.value ?? 0) : '—'} · RAM {formatShare(byKey.get(x.key)?.value ?? 0)}
            </span>
          </li>
        ))}
        <li className="flex items-center gap-2">
          <span className="size-2.5 shrink-0 rounded-sm bg-border-strong" aria-hidden />
          <span className="min-w-0 flex-1">System and services</span>
          <span className="text-muted">
            CPU {cpuMeasured ? formatShare(Math.max(0, (s.cpu_pct ?? 0) - stackTotal(cpu))) : '—'} · RAM{' '}
            {formatShare(Math.max(0, (s.ram_pct ?? 0) - stackTotal(ram)))}
          </span>
        </li>
      </ul>
      {cpuMeasured ? null : <p className="text-subtle">CPU per user isn't measured yet (it comes with agent 0.2.2).</p>}
      <p className="text-subtle">Open the server to see every user.</p>
    </div>
  )
}

function ServerTile({ s }: { s: RdpServer }) {
  const total = s.sessions_active + s.sessions_idle + s.sessions_disconnected
  const hot = (s.cpu_pct ?? 0) >= 85 || (s.ram_pct ?? 0) >= 90
  const loads = s.online === 'online' ? (s.user_loads ?? []) : []
  const cpu = stackSegments(loads, 'cpu')
  const ram = stackSegments(loads, 'ram')
  // Agents before 0.2.2 send no per-user CPU: never show that as 0 %.
  const cpuMeasured = loads.some((l) => l.cpu_pct != null)
  const top = [...loads].sort((a, b) => (b.cpu_pct ?? 0) - (a.cpu_pct ?? 0) || (b.mem_pct ?? 0) - (a.mem_pct ?? 0))[0]
  return (
    <Link
      to={`/devices/${s.id}?tab=users`}
      className={cn(
        'flex flex-col gap-1.5 rounded-lg border border-border bg-surface p-3 transition-colors duration-[120ms] hover:border-border-strong hover:bg-surface-2',
        s.online === 'offline' && 'border-crit-dot',
      )}
    >
      <div className="flex items-center gap-2">
        <StatusDot status={onlineStatus[s.online]} />
        <span className="truncate font-mono text-[12.5px] font-medium">{s.hostname}</span>
      </div>
      {/* Not a rack RDP server: say what it is (a shared PC, or a PC / server someone works on over RDP now). */}
      {s.type !== 'rdp_server' ? <div className="-mt-1 text-xs text-muted">{deviceTypeLabel[s.type]}</div> : null}
      {s.online === 'offline' ? (
        <div className="text-sm font-medium text-crit">Offline</div>
      ) : (
        <>
          <div className="flex items-baseline gap-1">
            <span className="text-lg font-semibold">{total}</span>
            <span className="text-xs text-subtle">{total === 1 ? 'session' : 'sessions'}</span>
          </div>
          <div className="flex flex-wrap gap-x-2 text-xs">
            <span className={s.sessions_active ? 'text-ok' : 'text-subtle'}>{s.sessions_active} active</span>
            <span className={s.sessions_idle ? 'text-warn' : 'text-subtle'}>{s.sessions_idle} idle</span>
            <span className="text-subtle">{s.sessions_disconnected} disconnected</span>
          </div>
        </>
      )}
      <div className={cn('text-xs', hot ? 'font-medium text-warn' : 'text-subtle')}>
        CPU {formatPct(s.cpu_pct)} · RAM {formatPct(s.ram_pct)}
      </div>
      {loads.length > 0 ? (
        <Tooltip content={<LoadLegend s={s} cpu={cpu} ram={ram} cpuMeasured={cpuMeasured} />}>
          <div className="flex flex-col gap-1">
            {cpuMeasured ? <StackBar label="CPU" segs={cpu} machine={s.cpu_pct} /> : null}
            <StackBar label="RAM" segs={ram} machine={s.ram_pct} />
            {top ? (
              <div className="truncate text-xs text-muted">
                Top: {top.username} · {cpuMeasured ? formatShare(top.cpu_pct) : `RAM ${formatShare(top.mem_pct)}`}
              </div>
            ) : null}
          </div>
        </Tooltip>
      ) : null}
      {s.serves_branch_name ? <div className="truncate text-xs text-muted">Serves {s.serves_branch_name}</div> : null}
    </Link>
  )
}

export function RdpPage() {
  const servers = useRdpServers()
  const tree = useTree()
  const [q, setQ] = useState('')
  const [serverId, setServerId] = useState('')
  const [branchId, setBranchId] = useState('')
  // "Servers of branch…": filters the server tiles, the server list and the live sessions.
  const [servesFilter, setServesFilter] = useState('')
  // ?state=idle etc.: the Overview "RDP sessions" numbers link here.
  const [params, setParams] = useSearchParams()
  const stateParam = params.get('state')
  const state: SessionState | '' = SESSION_STATES.includes(stateParam as SessionState) ? (stateParam as SessionState) : ''
  const sessions = useRdpSessions({ q, server_id: serverId, branch_id: branchId })
  const [hq, setHq] = useState('')
  const history = useRdpHistory({ username: hq, limit: 200 })
  const shownServers = servers.data?.items.filter((s) => matchesServesFilter(s, servesFilter))
  const shownIds = new Set(shownServers?.map((s) => s.id))
  const liveRows = sessions.data?.items.filter((s) => (!servesFilter || shownIds.has(s.server_id)) && (!state || s.state === state))
  const liveFiltered = !!(q || serverId || branchId || servesFilter || state)
  const noServers = servers.data?.items.length === 0

  function setState(v: string) {
    const next = new URLSearchParams(window.location.search)
    if (v) next.set('state', v)
    else next.delete('state')
    setParams(next, { replace: true })
  }

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="RDP sessions"
        description="Who is connected to which RDP server or shared PC, from which branch and room, and what they are running."
        actions={
          <>
            <Freshness asOf={sessions.data?.as_of} onRefresh={() => void sessions.refetch()} refreshing={sessions.isFetching} />
            <ExportButton page="rdp" params={{ q, server_id: serverId, branch_id: branchId, state, serves: servesFilter, user: hq }} />
          </>
        }
      />

      <Card className="mb-4">
        <CardHeader
          title="RDP hosts"
          description={
            shownServers
              ? [`${shownServers.filter((s) => s.online === 'online').length} of ${shownServers.length} online`, hostKindsText(countByType(shownServers))]
                  .filter(Boolean)
                  .join(' · ')
              : undefined
          }
          actions={
            <NativeSelect
              aria-label="Servers of branch"
              className="h-7 w-48 text-sm"
              value={servesFilter}
              onChange={(e) => {
                setServesFilter(e.target.value)
                setServerId('')
              }}
            >
              <option value="">Servers of all branches</option>
              {tree.data?.map((b) => (
                <option key={b.id} value={b.id}>
                  Servers of {b.name}
                </option>
              ))}
              <option value="none">Serving no branch</option>
            </NativeSelect>
          }
        />
        {/* Phones: one tile per row (two were half-width and cut the session counts). */}
        <div
          role="group"
          aria-label="RDP host tiles"
          className="grid grid-cols-1 gap-2 p-3 min-[480px]:grid-cols-2 sm:grid-cols-3 md:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-10"
        >
          {servers.isError && !servers.data ? (
            <div className="col-span-full">
              <ErrorState error={servers.error} onRetry={() => void servers.refetch()} />
            </div>
          ) : shownServers ? (
            shownServers.length === 0 ? (
              <p className="col-span-full px-1 py-4 text-sm text-muted">{noServers ? NO_RDP_HOSTS : 'No RDP host matches this filter.'}</p>
            ) : (
              shownServers.map((s) => <ServerTile key={s.id} s={s} />)
            )
          ) : (
            Array.from({ length: 10 }).map((_, i) => <Skeleton key={i} className="h-24" />)
          )}
        </div>
      </Card>

      <Tabs defaultValue="live">
        <TabsList>
          <TabsTrigger value="live">
            Live <span className="text-xs text-subtle">{liveRows?.length ?? ''}</span>
          </TabsTrigger>
          <TabsTrigger value="history">History</TabsTrigger>
        </TabsList>
        <TabsContent value="live" className="mt-4">
          <Card>
            <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
              <div className="relative min-w-[200px] flex-1">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
                <Input
                  aria-label="Search sessions"
                  placeholder="User, PC or app (e.g. Tally)…"
                  className="pl-8"
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                />
              </div>
              <NativeSelect aria-label="RDP host" className="w-48" value={serverId} onChange={(e) => setServerId(e.target.value)}>
                <option value="">All RDP hosts</option>
                {shownServers?.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.hostname}
                  </option>
                ))}
              </NativeSelect>
              <NativeSelect aria-label="Client branch" className="w-44" value={branchId} onChange={(e) => setBranchId(e.target.value)}>
                <option value="">All branches</option>
                {tree.data?.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.name}
                  </option>
                ))}
              </NativeSelect>
              <NativeSelect aria-label="Session state" className="w-40" value={state} onChange={(e) => setState(e.target.value)}>
                <option value="">All states</option>
                {SESSION_STATES.map((st) => (
                  <option key={st} value={st}>
                    {sessionStatus[st].label}
                  </option>
                ))}
              </NativeSelect>
            </div>
            {sessions.isError && !sessions.data ? (
              <ErrorState error={sessions.error} onRetry={() => void sessions.refetch()} />
            ) : (
              <SessionsTable
                sessions={liveRows}
                loading={sessions.isLoading}
                emptyHint={
                  liveFiltered ? 'No session matches these filters.' : noServers ? NO_RDP_HOSTS : 'No one is connected to an RDP host right now.'
                }
              />
            )}
          </Card>
        </TabsContent>
        <TabsContent value="history" className="mt-4">
          <Card>
            <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
              <div className="relative min-w-[200px] max-w-sm flex-1">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
                <Input aria-label="Search by user" placeholder="Username…" className="pl-8" value={hq} onChange={(e) => setHq(e.target.value)} />
              </div>
              <span className="text-xs text-subtle">Ended sessions (latest 200)</span>
            </div>
            {history.isError && !history.data ? (
              <ErrorState error={history.error} onRetry={() => void history.refetch()} />
            ) : (
              <SessionsTable
                sessions={history.data?.items}
                loading={history.isLoading}
                emptyHint={hq ? 'No ended session for this username.' : 'No ended RDP sessions are recorded yet.'}
              />
            )}
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  )
}
