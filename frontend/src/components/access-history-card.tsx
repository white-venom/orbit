// The device page's "Access history" card: every request to join Orbit (with the install code's name, the agent and
// Orbit Setup versions and, for users with the audit log right, the address it came from), every decision on it
// (approved, rejected, retired, ...) and every change Orbit made by itself ("Automatic", with the reason), newest
// first. Kept for good; rows made from older records when the history started say so, and a row from when the device
// had another name says "as <that name>". A list, not a table, so it fits the Overview's narrow right-hand column and a
// phone.
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { History } from 'lucide-react'
import {
  ACCESS_EVENT,
  accessHistoryApi,
  accessHistoryKey,
  actorText,
  codeText,
  formerName,
  FROM_OLDER_RECORDS,
  versionsText,
  type AccessHistoryItem,
} from '@/lib/access-history'
import { absoluteTime, relativeTime } from '@/lib/format'
import type { DeviceDetail } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { Card, CardHeader } from '@/components/ui/card'
import { EmptyState, ErrorState, Skeleton } from '@/components/ui/feedback'
import { StatusBadge } from '@/components/ui/status'

/** Entries shown before "Show all". */
const FIRST = 8

function Entry({ r, current }: { r: AccessHistoryItem; current: string }) {
  const code = codeText(r)
  const versions = versionsText(r)
  const codeLine = r.install_code ? `Install code: ${r.install_code}` : code ? 'No install code' : null
  const facts = [codeLine, versions].filter(Boolean).join(' · ')
  const who = [actorText(r), r.source_ip ? `from ${r.source_ip}` : null].filter(Boolean).join(' ')
  const old = formerName(r, current)
  const tail = [who, r.backfilled ? FROM_OLDER_RECORDS : null].filter(Boolean).join(' · ')
  return (
    <li className="flex flex-col gap-0.5 px-4 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <StatusBadge status={ACCESS_EVENT[r.event] ?? { kind: 'unknown', label: r.event }} />
          {old ? <span className="break-all font-mono text-xs text-muted">{old}</span> : null}
        </span>
        <span className="text-xs text-muted" title={relativeTime(r.at)}>
          {absoluteTime(r.at)}
        </span>
      </div>
      {r.note ? <span className="break-words text-sm text-text">{r.note}</span> : null}
      {facts ? <span className="break-words text-xs text-muted">{facts}</span> : null}
      {tail ? <span className="break-words text-xs text-subtle">{tail}</span> : null}
    </li>
  )
}

export function AccessHistoryCard({ d, className }: { d: Pick<DeviceDetail, 'id' | 'hostname'>; className?: string }) {
  const q = useQuery({ queryKey: accessHistoryKey(d.id), queryFn: () => accessHistoryApi.list(d.id), staleTime: 15_000 })
  const [all, setAll] = useState(false)
  const items = q.data?.items ?? []
  const total = q.data?.total ?? items.length
  const shown = all ? items : items.slice(0, FIRST)
  return (
    <Card className={className} data-testid="access-history">
      <CardHeader
        title="Access history"
        description="Every request to join Orbit, every decision on it and every change Orbit made by itself, newest first. Kept for good."
      />
      {q.isError && !q.data ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : q.isLoading ? (
        <div className="flex flex-col gap-2 p-4">
          <Skeleton className="h-4 w-3/4" />
          <Skeleton className="h-4 w-1/2" />
        </div>
      ) : items.length === 0 ? (
        <EmptyState icon={<History />} title="No access history yet">
          Requests to join and approvals show here from now on.
        </EmptyState>
      ) : (
        <>
          <ol className="flex flex-col divide-y divide-border" aria-label={`Access history of ${d.hostname}`}>
            {shown.map((r) => (
              <Entry key={r.id} r={r} current={d.hostname} />
            ))}
          </ol>
          {items.length > FIRST || total > items.length ? (
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border px-4 py-2">
              {items.length > FIRST ? (
                <Button size="sm" variant="ghost" onClick={() => setAll((v) => !v)}>
                  {all ? 'Show fewer' : `Show all ${items.length}`}
                </Button>
              ) : null}
              {total > items.length ? (
                <span className="text-xs text-subtle">
                  The newest {items.length} of {total} are listed.
                </span>
              ) : null}
            </div>
          ) : null}
        </>
      )}
    </Card>
  )
}
