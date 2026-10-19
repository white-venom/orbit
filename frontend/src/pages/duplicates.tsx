// Devices → Duplicates (request 119): one PC known several times, e.g. a network-scan entry, a Remote-Desktop-only
// entry and the PC Helper record. Read-only for now (GET /duplicates); Merge comes next.
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { CheckCircle2 } from 'lucide-react'
import { apiGet } from '@/lib/api'
import { absoluteTime, relativeTime } from '@/lib/format'
import { Card, CardHeader } from '@/components/ui/card'
import { EmptyState, ErrorState, PageHeader, Skeleton } from '@/components/ui/feedback'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'

export interface DuplicateDevice {
  id: number
  hostname: string
  state: string
  type: string
  discovered_by: string
  primary_ip: string | null
  last_seen_at: string | null
  reasons: string[]
}

export interface DuplicateGroup {
  keep_id: number
  devices: DuplicateDevice[]
}

/** How Orbit knows each record, in plain words. */
const SOURCE: Record<string, string> = {
  agent: 'PC Helper',
  scan: 'Network scan',
  rdp: 'Seen via Remote Desktop',
  manual: 'Added by hand',
}

export function DuplicatesPage() {
  const q = useQuery({
    queryKey: ['duplicates'],
    queryFn: () => apiGet<{ groups: DuplicateGroup[] }>('/duplicates'),
    staleTime: 30_000,
  })
  const groups = q.data?.groups ?? []

  return (
    <div className="mx-auto max-w-[1100px]">
      <PageHeader
        title="Duplicates"
        description="Records that are probably the same PC: the same name, MAC address or MeshCentral node, or the same IP address where one record has no agent. The record to keep comes first."
      />
      {q.isError && !q.data ? (
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      ) : q.isLoading ? (
        <Card className="flex flex-col gap-3 p-4">
          <Skeleton className="w-full" />
          <Skeleton className="w-full" />
          <Skeleton className="w-full" />
        </Card>
      ) : groups.length === 0 ? (
        <Card>
          <EmptyState icon={<CheckCircle2 className="text-ok" />} title="No duplicates">
            Every PC is listed once.
          </EmptyState>
        </Card>
      ) : (
        <div className="flex flex-col gap-4">
          <p className="text-sm text-muted">
            {groups.length} {groups.length === 1 ? 'group' : 'groups'}
          </p>
          {groups.map((g) => (
            <Card key={g.keep_id}>
              <CardHeader title={g.devices[0].hostname} description={`${g.devices.length} records`} />
              <ul className="divide-y divide-border">
                {g.devices.map((d) => (
                  <li key={d.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2.5">
                    <Link to={`/devices/${d.id}`} className="min-w-0 font-mono text-base text-link hover:underline [overflow-wrap:anywhere]">
                      {d.hostname}
                    </Link>
                    {d.id === g.keep_id ? <StatusBadge status={{ kind: 'ok', label: 'Keep' }} /> : null}
                    <span className="text-sm text-muted">{SOURCE[d.discovered_by] ?? d.discovered_by}</span>
                    <span className="text-sm text-muted">{d.state === 'approved' ? 'Approved' : 'Pending'}</span>
                    {d.primary_ip ? <span className="font-mono text-sm text-muted">{d.primary_ip}</span> : null}
                    {d.last_seen_at ? (
                      <Tooltip content={absoluteTime(d.last_seen_at)}>
                        <span className="text-sm text-subtle">seen {relativeTime(d.last_seen_at)}</span>
                      </Tooltip>
                    ) : null}
                    {d.reasons.length ? <span className="text-sm text-subtle">{d.reasons.join(', ')}</span> : null}
                  </li>
                ))}
              </ul>
            </Card>
          ))}
        </div>
      )}
    </div>
  )
}
