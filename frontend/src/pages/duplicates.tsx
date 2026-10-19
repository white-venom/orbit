// Devices → Duplicates (request 119): one PC known several times, e.g. a network-scan entry, a Remote-Desktop-only
// entry and the PC Helper record (GET /duplicates). Merge keeps the first record and retires the others into it.
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { CheckCircle2, Merge } from 'lucide-react'
import { apiGet, apiPost } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { absoluteTime, relativeTime } from '@/lib/format'
import { Button } from '@/components/ui/button'
import { Card, CardHeader } from '@/components/ui/card'
import { ConfirmDialog } from '@/components/ui/dialog'
import { useToast } from '@/components/ui/toast'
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

/** Merge one group: keep the first record, retire the others into it (POST /duplicates/merge). */
function MergeButton({ g }: { g: DuplicateGroup }) {
  const [open, setOpen] = useState(false)
  const qc = useQueryClient()
  const toast = useToast()
  const keep = g.devices.find((d) => d.id === g.keep_id) ?? g.devices[0]
  const others = g.devices.filter((d) => d.id !== keep.id)
  const merge = useMutation({
    mutationFn: () => apiPost<{ merged: number[] }>('/duplicates/merge', { keep_id: keep.id, merge_ids: others.map((d) => d.id) }),
    onSuccess: (r) => {
      toast.success(`Merged ${r.merged.length} ${r.merged.length === 1 ? 'record' : 'records'} into ${keep.hostname}`)
      setOpen(false)
      for (const key of ['duplicates', 'devices', 'tree', 'overview']) void qc.invalidateQueries({ queryKey: [key] })
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not merge'),
  })
  return (
    <>
      <Button size="sm" icon={<Merge />} onClick={() => setOpen(true)}>
        Merge
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={`Merge into ${keep.hostname}?`}
        body={
          <div className="flex flex-col gap-2">
            <p>
              Orbit keeps <strong className="font-medium text-text">{keep.hostname}</strong> ({SOURCE[keep.discovered_by] ?? keep.discovered_by})
              with its history, and retires:
            </p>
            <ul className="list-disc pl-5">
              {others.map((d) => (
                <li key={d.id}>
                  {d.hostname} ({SOURCE[d.discovered_by] ?? d.discovered_by})
                </li>
              ))}
            </ul>
            <p>Their Remote Desktop sessions move to the kept record, and old links to them open it. In the audit log.</p>
          </div>
        }
        confirmLabel="Merge"
        loading={merge.isPending}
        onConfirm={() => merge.mutate()}
      />
    </>
  )
}

export function DuplicatesPage() {
  const { can } = useAuth()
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
              <CardHeader
                title={g.devices[0].hostname}
                description={`${g.devices.length} records`}
                actions={can('devices.manage') ? <MergeButton g={g} /> : undefined}
              />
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
