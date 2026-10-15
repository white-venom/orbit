// Restrictions → Requests: "Ask IT for USB access" from the Orbit tray icon (Phase 3). A PC user asks with a reason and
// a time; IT approves (USB storage is unlocked on that PC through the normal unlock: same right, step-up and audit) or
// declines with an optional note. The PC user sees the answer on the tray icon. Unanswered requests expire after an hour.
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { LockOpen, X } from 'lucide-react'
import { absoluteTime, relativeTime } from '@/lib/format'
import { durationLabel, placeText, type RestrictionsSummary } from '@/lib/restrictions'
import {
  approveChoices,
  expiresText,
  outcomeText,
  requestStateView,
  requestsApi,
  usePendingRequests,
  type UsbRequest,
} from '@/lib/restriction-requests'
import { isStepUpCancelled } from '@/lib/step-up'
import { PcUserLine } from '@/components/pc-name'
import { Button } from '@/components/ui/button'
import { Card, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Dialog } from '@/components/ui/dialog'
import { EmptyState, ErrorState } from '@/components/ui/feedback'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'

const NOTE_MAX = 200

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : 'Something went wrong'
}

function timeOf(ts: string): string {
  const parts = absoluteTime(ts).split(', ')
  return parts[parts.length - 1]
}

function useNow(ms = 30_000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms)
    return () => clearInterval(t)
  }, [ms])
  return now
}

/** The tab's label with the number of requests waiting for IT. */
export function RequestsTabLabel() {
  const n = usePendingRequests().data?.pending ?? 0
  return (
    <>
      USB requests
      {n > 0 ? (
        <span className="rounded-sm bg-warn-soft px-1.5 text-xs font-medium text-warn" data-testid="usb-requests-count">
          {n}
          <span className="sr-only"> waiting for IT</span>
        </span>
      ) : null}
    </>
  )
}

function deviceCell(r: UsbRequest) {
  return (
    <span className="flex flex-col">
      <Link to={`/devices/${r.device_id}?tab=restrictions`} className="font-mono text-[12.5px] font-medium text-text hover:underline">
        {r.hostname}
      </Link>
      <PcUserLine user={r.user_name} />
      <span className="text-xs text-subtle">{placeText(r.branch_name, r.room_name)}</span>
    </span>
  )
}

export function RequestsTab({ summary }: { summary: RestrictionsSummary | undefined }) {
  const pending = usePendingRequests()
  const history = useQuery({ queryKey: ['restrictions', 'requests', 'history'], queryFn: () => requestsApi.list('history') })
  const now = useNow()
  const [approving, setApproving] = useState<UsbRequest | null>(null)
  const [declining, setDeclining] = useState<UsbRequest | null>(null)
  const max = summary?.unlock_max_minutes ?? 240

  const who: Column<UsbRequest> = {
    key: 'who',
    header: 'Asked by',
    sort: (r) => r.username,
    cell: (r) => (
      <span className="flex flex-col">
        <span className="font-mono text-[12.5px]">{r.username}</span>
        <span className="text-xs text-subtle">name typed on the PC</span>
        {r.username_signed_in === true ? (
          <span className="text-xs text-muted">signed in on this PC now</span>
        ) : r.username_signed_in === false ? (
          <span className="text-xs text-warn">not signed in on this PC now</span>
        ) : null}
      </span>
    ),
  }
  const why: Column<UsbRequest> = {
    key: 'why',
    header: 'Why',
    className: 'min-w-48 whitespace-normal',
    hideBelow: 'md',
    cell: (r) => <span className="text-text">{r.reason}</span>,
  }
  const pendingCols: Column<UsbRequest>[] = [
    {
      key: 'asked',
      header: 'Asked',
      sort: (r) => r.created_at,
      cell: (r) => (
        <span className="flex flex-col">
          <Tooltip content={absoluteTime(r.created_at)}>
            <span className="text-text">{relativeTime(r.created_at)}</span>
          </Tooltip>
          <span className="text-xs text-subtle">{expiresText(r.expires_at, now)}</span>
        </span>
      ),
    },
    { key: 'host', header: 'Device', sort: (r) => r.hostname, cell: deviceCell },
    who,
    why,
    { key: 'minutes', header: 'For', sort: (r) => r.minutes, cell: (r) => durationLabel(r.minutes) },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      align: 'right',
      cell: (r) =>
        r.can_decide ? (
          <span className="flex justify-end gap-2">
            <Button size="sm" variant="primary" icon={<LockOpen />} onClick={() => setApproving(r)}>
              Approve
            </Button>
            <Button size="sm" icon={<X />} onClick={() => setDeclining(r)}>
              Decline
            </Button>
          </span>
        ) : null,
    },
  ]
  const historyCols: Column<UsbRequest>[] = [
    {
      key: 'asked',
      header: 'Asked',
      sort: (r) => r.created_at,
      cell: (r) => <span className="text-text">{absoluteTime(r.created_at)}</span>,
    },
    { key: 'host', header: 'Device', sort: (r) => r.hostname, cell: deviceCell },
    who,
    why,
    {
      key: 'result',
      header: 'Result',
      sort: (r) => r.state,
      className: 'whitespace-normal',
      cell: (r) => (
        <span className="flex flex-col gap-0.5">
          <StatusBadge status={requestStateView[r.state]} />
          <span className="text-xs text-subtle">{outcomeText(r, timeOf)}</span>
        </span>
      ),
    },
  ]
  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader
          title="Waiting for IT"
          description="PC users ask for USB access from the Orbit icon near the clock while USB drives are blocked on their PC. Approve unlocks USB storage on that PC for the time; unanswered requests expire after an hour."
        />
        {pending.isError ? (
          <ErrorState error={pending.error} onRetry={() => void pending.refetch()} />
        ) : (
          <DataTable
            caption="USB access requests waiting for IT"
            rows={pending.data?.items}
            loading={pending.isLoading}
            columns={pendingCols}
            rowKey={(r) => r.id}
            initialSort={{ key: 'asked', dir: 'asc' }}
            empty={<EmptyState title="No requests waiting">New requests show here within 30 seconds.</EmptyState>}
          />
        )}
      </Card>
      <Card>
        <CardHeader title="Answered and expired" description="Who asked, why, and what IT decided (the unlocks are also in the compliance report)." />
        {history.isError ? (
          <ErrorState error={history.error} onRetry={() => void history.refetch()} />
        ) : (
          <DataTable
            caption="Earlier USB access requests"
            rows={history.data?.items}
            loading={history.isLoading}
            columns={historyCols}
            rowKey={(r) => r.id}
            initialSort={{ key: 'asked', dir: 'desc' }}
            empty={<EmptyState title="No earlier requests" />}
          />
        )}
      </Card>
      {approving ? <ApproveDialog r={approving} max={max} onClose={() => setApproving(null)} /> : null}
      {declining ? <DeclineDialog r={declining} onClose={() => setDeclining(null)} /> : null}
    </div>
  )
}

function ApproveDialog({ r, max, onClose }: { r: UsbRequest; max: number; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const choices = approveChoices(r.minutes, max)
  const [minutes, setMinutes] = useState(choices.some((c) => c.minutes === r.minutes) ? r.minutes : choices[choices.length - 1]?.minutes ?? 30)
  const [note, setNote] = useState('')
  const [error, setError] = useState<string | null>(null)
  const go = useMutation({
    mutationFn: () => requestsApi.approve(r.id, { minutes, note: note.trim() }),
    onSuccess: (a) => {
      void qc.invalidateQueries({ queryKey: ['restrictions'] })
      onClose()
      toast.success(`USB unlocked on ${a.hostname}${a.until ? ` until ${timeOf(a.until)}` : ''}. ${a.username} sees the answer on the Orbit icon.`)
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(errorText(e))
    },
  })
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Unlock USB on ${r.hostname} for ${r.username}?`}
      description="USB storage is unlocked on that PC for the time below, like an unlock on the device page; the PC locks it again by itself when the time is up."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" icon={<LockOpen />} loading={go.isPending} onClick={() => go.mutate()}>
            Approve
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <p className="text-sm text-muted">
          <span className="font-medium text-text">Why: </span>
          {r.reason}
        </p>
        <Field label="For how long" help={`${r.username} asked for ${durationLabel(r.minutes)}.`}>
          {(p) => (
            <NativeSelect {...p} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
              {choices.map((c) => (
                <option key={c.minutes} value={c.minutes}>
                  {c.label}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Field label="Note to the PC user (optional)" help="Shown with the answer on the Orbit icon.">
          {(p) => (
            <Input
              {...p}
              value={note}
              maxLength={NOTE_MAX}
              placeholder="e.g. Copy only the KYC folder"
              onChange={(e) => setNote(e.target.value)}
            />
          )}
        </Field>
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}

function DeclineDialog({ r, onClose }: { r: UsbRequest; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [note, setNote] = useState('')
  const [error, setError] = useState<string | null>(null)
  const go = useMutation({
    mutationFn: () => requestsApi.decline(r.id, { note: note.trim() }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['restrictions', 'requests'] })
      onClose()
      toast.success(`Request declined. ${r.username} sees it on the Orbit icon.`)
    },
    onError: (e) => setError(errorText(e)),
  })
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Decline the USB request from ${r.username} on ${r.hostname}?`}
      description="Nothing changes on the PC. The PC user sees that IT declined, with your note."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger" icon={<X />} loading={go.isPending} onClick={() => go.mutate()}>
            Decline
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <p className="text-sm text-muted">
          <span className="font-medium text-text">Why: </span>
          {r.reason}
        </p>
        <Field label="Note to the PC user (optional)">
          {(p) => (
            <Input
              {...p}
              value={note}
              maxLength={NOTE_MAX}
              placeholder="e.g. Ask your manager first"
              onChange={(e) => setNote(e.target.value)}
            />
          )}
        </Field>
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}
