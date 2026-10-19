import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Search } from 'lucide-react'
import { useRdpHistory, useRdpServers, useRdpSessions, useTree } from '@/lib/queries'
import { formatPct } from '@/lib/format'
import { deviceTypeLabel, onlineStatus, sessionStatus } from '@/lib/status'
import { matchesServesFilter } from '@/lib/serves'
import { cn } from '@/lib/utils'
import { formatShare, stackSegments, stackTotal, type StackSegment } from '@/lib/users'
import { countByType, groupByBranch, hostHealth, hostKindsText, loadLevel, NO_RDP_HOSTS, sortBySessions, type HostHealth } from '@/lib/rdp-hosts'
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
  // "contents": the label and the bar are two cells of the tile's bar grid (they line up with the CPU / RAM meters).
  return (
    <div className="contents">
      <span className="text-xs text-subtle">{label}</span>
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


const HEALTH_BORDER: Record<HostHealth, string> = {
  ok: 'border-l-ok-dot',
  warn: 'border-l-warn-dot',
  crit: 'border-l-crit-dot',
}


const TILE_GRID = 'grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4'


/** "RAM 18.2 / 32 GB" when the total is known, else just the percentage. */
function ramText(s: RdpServer): string {
  if (s.ram_pct == null) return `RAM ${formatPct(null)}`
  if (!s.mem_total_mb) return `RAM ${formatPct(s.ram_pct)}`
  const total = s.mem_total_mb / 1024
  return `RAM ${((total * s.ram_pct) / 100).toFixed(1)} / ${total >= 10 ? Math.round(total) : total.toFixed(1)} GB`
}

function MeterBar({ pct, health }: { pct: number | null; health: HostHealth }) {
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-sm bg-surface-3" aria-hidden>
      <div
        className={cn('h-full', health === 'crit' ? 'bg-crit-dot' : health === 'warn' ? 'bg-warn-dot' : 'bg-ok-dot')}
        style={{ width: `${Math.max(0, Math.min(100, pct ?? 0))}%` }}
      />
    </div>
  )
}

function ServerTile({ s }: { s: RdpServer }) {
  const total = s.sessions_active + s.sessions_idle + s.sessions_disconnected
  const health = hostHealth(s)
  const alias = s.alias?.trim()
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
        'flex min-w-0 flex-col gap-2 rounded-lg border border-border bg-surface p-3 transition-colors duration-[120ms] hover:border-border-strong hover:bg-surface-2',
        // Only a host that needs a look gets the coloured edge; healthy ones stay quiet.
        // (+3 px padding on quiet tiles keeps their text in line with the 4 px edge of the others).
        health === 'ok' ? 'pl-[15px]' : ['border-l-4', HEALTH_BORDER[health]],
      )}
      data-health={health}
      aria-label={`${s.hostname} ${total} ${total === 1 ? 'session' : 'sessions'}${s.online === 'offline' ? ', offline' : ''}`}
    >
      <div className="flex items-start gap-2">
        <span className="mt-1 shrink-0">
          <StatusDot status={onlineStatus[s.online]} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="break-words text-sm font-semibold leading-tight">{alias || s.hostname}</div>
          {alias ? <div className="break-all font-mono text-xs text-muted">{s.hostname}</div> : null}
          <div className="mt-0.5 text-xs text-subtle">
            {s.branch_name ? (
              <>
                {s.branch_name}
                {s.room_name ? <span> → </span> : null}
                {s.room_name}
              </>
            ) : (
              <span>No branch yet</span>
            )}
            {s.primary_ip ? <span className="font-mono"> · {s.primary_ip}</span> : null}
          </div>
          {/* Not a rack RDP server: say what it is (a shared PC, or a PC / server someone works on over RDP now). */}
          {s.type !== 'rdp_server' ? <div className="text-xs text-muted">{deviceTypeLabel[s.type]}</div> : null}
        </div>
      </div>
      {s.online === 'offline' ? (
        <div className="text-sm font-medium text-crit">Offline</div>
      ) : (
        <div className="flex flex-wrap items-baseline gap-x-1.5 text-xs">
          <span className="text-lg font-semibold tabular-nums">{total}</span>
          <span className="text-subtle">{total === 1 ? 'session:' : 'sessions:'}</span>
          <span className={s.sessions_active ? 'text-ok' : 'text-subtle'}>{s.sessions_active} active</span>
          <span className="text-subtle">·</span>
          <span className={s.sessions_idle ? 'text-warn' : 'text-subtle'}>{s.sessions_idle} idle</span>
          <span className="text-subtle">·</span>
          <span className="text-subtle">{s.sessions_disconnected} disconnected</span>
        </div>
      )}
      {/* Value beside its bar (two rows instead of four), and one grid for every bar on the tile so they line up. */}
      <div className="grid grid-cols-[auto_minmax(0,1fr)] items-center gap-x-2 gap-y-1.5 text-xs text-muted">
        <span className="tabular-nums">CPU {formatPct(s.cpu_pct)}</span>
        <MeterBar pct={s.cpu_pct} health={loadLevel(s.cpu_pct)} />
        <span className="tabular-nums">{ramText(s)}</span>
        <MeterBar pct={s.ram_pct} health={loadLevel(s.ram_pct)} />
        {loads.length > 0 ? (
          <Tooltip content={<LoadLegend s={s} cpu={cpu} ram={ram} cpuMeasured={cpuMeasured} />}>
            <div className="col-span-2 grid grid-cols-subgrid items-center gap-y-1">
              {cpuMeasured ? <StackBar label="CPU" segs={cpu} machine={s.cpu_pct} /> : null}
              <StackBar label="RAM" segs={ram} machine={s.ram_pct} />
              {top ? (
                <div className="col-span-2 break-words text-xs text-subtle">
                  Top: {top.username} · {cpuMeasured ? formatShare(top.cpu_pct) : `RAM ${formatShare(top.mem_pct)}`}
                </div>
              ) : null}
            </div>
          </Tooltip>
        ) : null}
      </div>
      {s.serves_branch_name ? <div className="break-words text-xs text-subtle">Serves {s.serves_branch_name}</div> : null}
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
        {/* Wide tiles so names fit; one per row on phones. With all branches shown, tiles sit under a branch heading. */}
        <div role="group" aria-label="RDP host tiles" className="flex flex-col gap-4 p-3">
          {servers.isError && !servers.data ? (
            <ErrorState error={servers.error} onRetry={() => void servers.refetch()} />
          ) : shownServers ? (
            shownServers.length === 0 ? (
              <p className="px-1 py-4 text-sm text-muted">{noServers ? NO_RDP_HOSTS : 'No RDP host matches this filter.'}</p>
            ) : servesFilter ? (
              <div className={TILE_GRID}>
                {sortBySessions(shownServers).map((s) => (
                  <ServerTile key={s.id} s={s} />
                ))}
              </div>
            ) : (
              groupByBranch(shownServers).map(([branch, list]) => (
                <section key={branch} aria-label={branch}>
                  <h3 className="mb-2 text-sm font-semibold text-muted">
                    {branch} <span className="text-xs font-normal text-subtle">{list.length}</span>
                  </h3>
                  <div className={TILE_GRID}>
                    {list.map((s) => (
                      <ServerTile key={s.id} s={s} />
                    ))}
                  </div>
                </section>
              ))
            )
          ) : (
            <div className={TILE_GRID}>
              {Array.from({ length: 6 }).map((_, i) => (
                <Skeleton key={i} className="h-40" />
              ))}
            </div>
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
