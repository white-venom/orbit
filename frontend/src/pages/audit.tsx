import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Search } from 'lucide-react'
import { useAudit } from '@/lib/queries'
import { absoluteTime, ipSortKey } from '@/lib/format'
import { auditActionLabel, auditTarget, auditValue } from '@/lib/audit'
import type { AuditEntry } from '@/lib/types'
import { Card } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, ErrorState, PageHeader } from '@/components/ui/feedback'
import { Input } from '@/components/ui/form'
import { OverflowList } from '@/components/overflow-list'
import { ExportButton } from '@/components/export/export-button'

function actionKind(a: string): string {
  if (a.includes('fail') || a.includes('denied') || a.includes('locked')) return 'text-crit'
  if (a.includes('delete') || a.includes('retire') || a.includes('disable')) return 'text-warn'
  return 'text-text'
}

function Target({ e }: { e: AuditEntry }) {
  const t = auditTarget(e)
  if (!t) return <span className="text-subtle">—</span>
  // Devices open their page (a retired device shows "not found", which is also the truth).
  if (t.linkId !== null)
    return (
      <Link to={`/devices/${t.linkId}`} className="text-link hover:underline">
        {t.text}
      </Link>
    )
  return <span>{t.text}</span>
}

export function AuditPage() {
  const [action, setAction] = useState('')
  const q = useAudit({ action, limit: 500 })

  const cols: Column<AuditEntry>[] = [
    { key: 'at', header: 'Time', sort: (e) => Date.parse(e.at), cell: (e) => <span className="text-muted">{absoluteTime(e.at)}</span> },
    { key: 'user', header: 'User', sort: (e) => e.username, cell: (e) => <span className="font-medium">{e.username || 'Unknown'}</span> },
    {
      key: 'action',
      header: 'Action',
      sort: (e) => e.action,
      // Plain English first; the key underneath is what the filter box searches.
      cell: (e) => (
        <span className="flex flex-col leading-tight">
          <span className={actionKind(e.action)}>{auditActionLabel(e.action)}</span>
          <span className="font-mono text-xs text-subtle">{e.action}</span>
        </span>
      ),
    },
    { key: 'target', header: 'Target', cell: (e) => <Target e={e} />, hideBelow: 'md' },
    {
      key: 'detail',
      header: 'Detail',
      className: 'max-w-[360px]',
      cell: (e) => (
        <OverflowList
          items={Object.entries(e.detail ?? {}).map(([k, v]) => ({ key: k, label: k.replace(/_/g, ' '), detail: auditValue(v) }))}
          shown={0}
          noun={['detail', 'details']}
          title={`${auditActionLabel(e.action)} · ${absoluteTime(e.at)}`}
          empty={<span className="text-subtle">—</span>}
        />
      ),
      hideBelow: 'lg',
    },
    { key: 'ip', header: 'From IP', mono: true, sort: (e) => ipSortKey(e.ip), cell: (e) => e.ip ?? '—', hideBelow: 'md' },
  ]

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Audit log"
        description="Who did what and when. Every sign-in and change is recorded here."
        actions={<ExportButton page="audit" params={{ action }} />}
      />
      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
          <div className="relative min-w-[200px] max-w-sm flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
            <Input
              aria-label="Filter by action"
              placeholder="Action (e.g. login, approve, device)…"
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
            empty={<EmptyState title="No entries found">{action ? 'Try a shorter word, such as login or device.' : undefined}</EmptyState>}
          />
        )}
      </Card>
    </div>
  )
}
