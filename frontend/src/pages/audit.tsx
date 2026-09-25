import { useState } from 'react'
import { Search } from 'lucide-react'
import { useAudit } from '@/lib/queries'
import { absoluteTime } from '@/lib/format'
import type { AuditEntry } from '@/lib/types'
import { Card } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, ErrorState, PageHeader } from '@/components/ui/feedback'
import { Input } from '@/components/ui/form'
import { Tooltip } from '@/components/ui/tooltip'

function actionKind(a: string): string {
  if (a.includes('fail')) return 'text-crit'
  if (a.includes('delete') || a.includes('retire') || a.includes('disable')) return 'text-warn'
  return 'text-text'
}

export function AuditPage() {
  const [action, setAction] = useState('')
  const q = useAudit({ action, limit: 500 })

  const cols: Column<AuditEntry>[] = [
    { key: 'at', header: 'Time', sort: (e) => Date.parse(e.at), cell: (e) => <span className="text-muted">{absoluteTime(e.at)}</span> },
    { key: 'user', header: 'User', sort: (e) => e.username, cell: (e) => <span className="font-medium">{e.username ?? '—'}</span> },
    { key: 'action', header: 'Action', mono: true, sort: (e) => e.action, cell: (e) => <span className={actionKind(e.action)}>{e.action}</span> },
    {
      key: 'target',
      header: 'Target',
      cell: (e) => (e.target_type ? `${e.target_type}${e.target_id !== null ? ` #${e.target_id}` : ''}` : '—'),
      hideBelow: 'md',
    },
    {
      key: 'detail',
      header: 'Detail',
      className: 'max-w-[360px]',
      cell: (e) => {
        const s = Object.keys(e.detail ?? {}).length ? JSON.stringify(e.detail) : ''
        return s ? (
          <Tooltip content={<pre className="whitespace-pre-wrap font-mono">{JSON.stringify(e.detail, null, 2)}</pre>}>
            <span className="block truncate font-mono text-xs text-muted">{s}</span>
          </Tooltip>
        ) : (
          <span className="text-subtle">—</span>
        )
      },
      hideBelow: 'lg',
    },
    { key: 'ip', header: 'From IP', mono: true, cell: (e) => e.ip ?? '—', hideBelow: 'md' },
  ]

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader title="Audit log" description="Kisne, kab, kya kiya — har login aur har change yahan record hota hai." />
      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
          <div className="relative min-w-[200px] max-w-sm flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
            <Input
              aria-label="Filter by action"
              placeholder="Action (jaise login, device.approve)…"
              className="pl-8"
              value={action}
              onChange={(e) => setAction(e.target.value)}
            />
          </div>
          <span className="ml-auto text-xs text-subtle">{q.data ? `${q.data.total} entries` : null}</span>
        </div>
        {q.isError && !q.data ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : (
          <DataTable
            caption="Audit log"
            rows={q.data?.items}
            loading={q.isLoading}
            columns={cols}
            rowKey={(e) => e.id}
            initialSort={{ key: 'at', dir: 'desc' }}
            empty={<EmptyState title="Koi entry nahi mili" />}
          />
        )}
      </Card>
    </div>
  )
}
