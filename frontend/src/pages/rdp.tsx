import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Search } from 'lucide-react'
import { useRdpHistory, useRdpServers, useRdpSessions, useTree } from '@/lib/queries'
import { formatPct } from '@/lib/format'
import { onlineStatus } from '@/lib/status'
import { cn } from '@/lib/utils'
import type { RdpServer } from '@/lib/types'
import { Card, CardHeader } from '@/components/ui/card'
import { ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Input, NativeSelect } from '@/components/ui/form'
import { StatusDot } from '@/components/ui/status'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { SessionsTable } from './device-detail'

function ServerTile({ s }: { s: RdpServer }) {
  const total = s.sessions_active + s.sessions_idle + s.sessions_disconnected
  const hot = (s.cpu_pct ?? 0) >= 85 || (s.ram_pct ?? 0) >= 90
  return (
    <Link
      to={`/devices/${s.id}`}
      className={cn(
        'flex flex-col gap-1.5 rounded-lg border border-border bg-surface p-3 transition-colors duration-[120ms] hover:border-border-strong hover:bg-surface-2',
        s.online === 'offline' && 'border-crit-dot',
      )}
    >
      <div className="flex items-center gap-2">
        <StatusDot status={onlineStatus[s.online]} />
        <span className="truncate font-mono text-[12.5px] font-medium">{s.hostname}</span>
      </div>
      <div className="flex items-baseline gap-1">
        <span className="text-lg font-semibold">{s.online === 'offline' ? '—' : total}</span>
        <span className="text-xs text-subtle">sessions</span>
      </div>
      <div className="flex gap-2 text-xs">
        <span className={s.sessions_active ? 'text-ok' : 'text-subtle'}>{s.sessions_active} active</span>
        <span className={s.sessions_idle ? 'text-warn' : 'text-subtle'}>{s.sessions_idle} idle</span>
        <span className="text-subtle">{s.sessions_disconnected} disc.</span>
      </div>
      <div className={cn('text-xs', hot ? 'font-medium text-warn' : 'text-subtle')}>
        CPU {formatPct(s.cpu_pct)} · RAM {formatPct(s.ram_pct)}
      </div>
    </Link>
  )
}

export function RdpPage() {
  const servers = useRdpServers()
  const tree = useTree()
  const [q, setQ] = useState('')
  const [serverId, setServerId] = useState('')
  const [branchId, setBranchId] = useState('')
  const sessions = useRdpSessions({ q, server_id: serverId, branch_id: branchId })
  const [hq, setHq] = useState('')
  const history = useRdpHistory({ username: hq, limit: 200 })

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="RDP sessions"
        description="Kaunsa PC, kis branch ke kis room se, kis RDP server pe, kaunsa software chala raha hai."
        actions={<Freshness asOf={sessions.data?.as_of} onRefresh={() => void sessions.refetch()} refreshing={sessions.isFetching} />}
      />

      <Card className="mb-4">
        <CardHeader
          title="RDP servers"
          description={
            servers.data
              ? `${servers.data.items.filter((s) => s.online === 'online').length} of ${servers.data.items.length} online`
              : undefined
          }
        />
        <div className="grid grid-cols-2 gap-2 p-3 sm:grid-cols-3 md:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-10">
          {servers.isError && !servers.data ? (
            <div className="col-span-full">
              <ErrorState error={servers.error} onRetry={() => void servers.refetch()} />
            </div>
          ) : servers.data ? (
            servers.data.items.map((s) => <ServerTile key={s.id} s={s} />)
          ) : (
            Array.from({ length: 10 }).map((_, i) => <Skeleton key={i} className="h-24" />)
          )}
        </div>
      </Card>

      <Tabs defaultValue="live">
        <TabsList>
          <TabsTrigger value="live">
            Live <span className="text-xs text-subtle">{sessions.data?.total ?? ''}</span>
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
                  placeholder="User, PC ya software (jaise Tally)…"
                  className="pl-8"
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                />
              </div>
              <NativeSelect aria-label="RDP server" className="w-48" value={serverId} onChange={(e) => setServerId(e.target.value)}>
                <option value="">All servers</option>
                {servers.data?.items.map((s) => (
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
            </div>
            {sessions.isError && !sessions.data ? (
              <ErrorState error={sessions.error} onRetry={() => void sessions.refetch()} />
            ) : (
              <SessionsTable sessions={sessions.data?.items} loading={sessions.isLoading} />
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
              <span className="text-xs text-subtle">Khatam ho chuke sessions (latest 200)</span>
            </div>
            {history.isError && !history.data ? (
              <ErrorState error={history.error} onRetry={() => void history.refetch()} />
            ) : (
              <SessionsTable sessions={history.data?.items} loading={history.isLoading} />
            )}
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  )
}
