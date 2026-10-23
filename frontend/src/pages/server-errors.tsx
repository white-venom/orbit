// Admin → Server errors (super admins, request 149): Orbit's own errors, grouped, so nobody has to read the VM's log.
// Click a row for the full traceback. Deleting asks "Confirm it's you" (lib/api.ts does that).
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { CheckCircle2, Search, Trash2 } from 'lucide-react'
import { absoluteTime, relativeTime } from '@/lib/format'
import { isStepUpCancelled } from '@/lib/step-up'
import {
  serverErrorsApi,
  storageText,
  useServerErrors,
  whereText,
  type ServerErrorFilter,
  type ServerErrorItem,
} from '@/lib/server-errors'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Input, NativeSelect } from '@/components/ui/form'
import { EmptyState, ErrorState, PageHeader, Skeleton } from '@/components/ui/feedback'
import { DataTable, type Column } from '@/components/ui/data-table'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'

type Pending = { kind: 'one'; item: ServerErrorItem } | { kind: 'resolved' } | { kind: 'all' } | null

export function ServerErrorsPage() {
  const [status, setStatus] = useState<ServerErrorFilter>('open')
  const [search, setSearch] = useState('')
  const [openId, setOpenId] = useState<number | null>(null)
  const [confirm, setConfirm] = useState<Pending>(null)
  const q = useServerErrors(status, search.trim())
  const qc = useQueryClient()
  const toast = useToast()
  const data = q.data

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ['server-errors'] })
    void qc.invalidateQueries({ queryKey: ['server-error'] })
  }
  const fail = (fallback: string) => (e: unknown) => {
    if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : fallback)
  }

  const resolve = useMutation({
    mutationFn: (id: number) => serverErrorsApi.resolve(id),
    onSuccess: () => {
      toast.success('Marked resolved')
      refresh()
    },
    onError: fail('Could not mark it resolved'),
  })
  const remove = useMutation({
    mutationFn: async (p: NonNullable<Pending>) => {
      if (p.kind === 'one') {
        await serverErrorsApi.remove(p.item.id)
        return 1
      }
      return (await serverErrorsApi.clear(p.kind)).removed
    },
    onSuccess: (n) => {
      toast.success(n === 1 ? 'Deleted 1 error' : `Deleted ${n} errors`)
      setConfirm(null)
      setOpenId(null)
      refresh()
    },
    onError: fail('Could not delete'),
  })

  const cols: Column<ServerErrorItem>[] = [
    {
      key: 'last',
      header: 'Last seen',
      sort: (e) => e.last_seen,
      sortDescFirst: true,
      cell: (e) => <span title={absoluteTime(e.last_seen)}>{relativeTime(e.last_seen)}</span>,
    },
    { key: 'count', header: 'Count', align: 'right', sort: (e) => e.count, sortDescFirst: true, cell: (e) => e.count },
    { key: 'type', header: 'Type', mono: true, sort: (e) => e.exc_type, cell: (e) => e.exc_type },
    {
      key: 'message',
      header: 'Message',
      cell: (e) => <span className="line-clamp-2 break-all">{e.message || '—'}</span>,
    },
    { key: 'where', header: 'Where', hideBelow: 'lg', cell: (e) => <span className="break-all">{whereText(e)}</span> },
    {
      key: 'status',
      header: 'Status',
      hideBelow: 'md',
      cell: (e) =>
        e.status === 'open' ? (
          <StatusBadge status={{ kind: 'warn', label: 'Open' }} />
        ) : (
          <StatusBadge status={{ kind: 'ok', label: 'Resolved' }} />
        ),
    },
  ]

  const header = data
    ? `${data.open} open · ${data.resolved} resolved · ${storageText(data.storage_bytes)} used. Kept until you delete them (at most ${data.max_groups.toLocaleString('en-IN')} kinds; the oldest resolved go first).`
    : 'Errors on the Orbit server, grouped by kind.'

  return (
    <div className="mx-auto max-w-[1200px]">
      <PageHeader
        title="Server errors"
        description={header}
        actions={
          <>
            <Button icon={<Trash2 />} onClick={() => setConfirm({ kind: 'resolved' })} disabled={!data?.resolved}>
              Delete all resolved
            </Button>
            <Button
              variant="danger"
              icon={<Trash2 />}
              onClick={() => setConfirm({ kind: 'all' })}
              disabled={!data || data.open + data.resolved === 0}
            >
              Delete all
            </Button>
          </>
        }
      />
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="relative w-full max-w-[320px]">
          <Search className="pointer-events-none absolute left-2 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
          <Input
            className="pl-8"
            placeholder="Search type, message or path"
            aria-label="Search server errors"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <NativeSelect
          aria-label="Show"
          value={status}
          onChange={(e) => setStatus(e.target.value as ServerErrorFilter)}
          className="w-[150px]"
        >
          <option value="open">Open</option>
          <option value="resolved">Resolved</option>
          <option value="all">All</option>
        </NativeSelect>
      </div>
      <Card>
        {q.isError && !data ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : (
          <DataTable
            caption="Server errors"
            rows={data?.items}
            loading={q.isLoading}
            columns={cols}
            rowKey={(e) => e.id}
            onRowClick={(e) => setOpenId(e.id)}
            rowLinked
            initialSort={{ key: 'last', dir: 'desc' }}
            empty={
              <EmptyState title={status === 'open' ? 'No open server errors' : 'No server errors'}>
                Errors on the Orbit server show here as they happen.
              </EmptyState>
            }
          />
        )}
      </Card>
      {openId !== null ? (
        <ErrorDialog
          id={openId}
          onClose={() => setOpenId(null)}
          onResolve={(id) => resolve.mutate(id)}
          resolving={resolve.isPending}
          onDelete={(item) => {
            setOpenId(null)
            setConfirm({ kind: 'one', item })
          }}
        />
      ) : null}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(v) => !v && setConfirm(null)}
        title={
          confirm?.kind === 'one'
            ? `Delete the error ${confirm.item.exc_type}?`
            : confirm?.kind === 'resolved'
              ? 'Delete all resolved server errors?'
              : 'Delete all server errors?'
        }
        body="They can't be brought back. You will be asked to confirm it is you."
        confirmLabel={confirm?.kind === 'one' ? 'Delete error' : confirm?.kind === 'resolved' ? 'Delete resolved' : 'Delete all'}
        loading={remove.isPending}
        onConfirm={() => confirm && remove.mutate(confirm)}
      />
    </div>
  )
}

function ErrorDialog({
  id,
  onClose,
  onResolve,
  resolving,
  onDelete,
}: {
  id: number
  onClose: () => void
  onResolve: (id: number) => void
  resolving: boolean
  onDelete: (item: ServerErrorItem) => void
}) {
  const q = useQuery({ queryKey: ['server-error', id], queryFn: () => serverErrorsApi.get(id) })
  const e = q.data
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      size="detail"
      title={e ? e.exc_type : 'Server error'}
      description={e ? `${e.count} times · first ${absoluteTime(e.first_seen)} · last ${absoluteTime(e.last_seen)}` : undefined}
      footer={
        e ? (
          <>
            <Button variant="danger" icon={<Trash2 />} onClick={() => onDelete(e)}>
              Delete
            </Button>
            {e.status === 'open' ? (
              <Button variant="primary" icon={<CheckCircle2 />} loading={resolving} onClick={() => onResolve(e.id)}>
                Mark resolved
              </Button>
            ) : null}
          </>
        ) : null
      }
    >
      {q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : !e ? (
        <Skeleton className="h-40" />
      ) : (
        <div className="space-y-3 text-sm">
          <p className="break-all">{e.message || '—'}</p>
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
            <dt className="text-muted">Where</dt>
            <dd className="break-all">{whereText(e)}</dd>
            <dt className="text-muted">Code</dt>
            <dd className="break-all font-mono">{e.location || '—'}</dd>
            <dt className="text-muted">Status</dt>
            <dd>{e.status === 'open' ? 'Open' : `Resolved${e.resolved_by ? ` by ${e.resolved_by}` : ''}`}</dd>
          </dl>
          <pre
            aria-label="Traceback"
            className="max-h-[50vh] overflow-auto whitespace-pre-wrap break-all rounded-md border border-border bg-surface-2 p-3 font-mono text-xs"
          >
            {e.traceback}
          </pre>
        </div>
      )}
    </Dialog>
  )
}
