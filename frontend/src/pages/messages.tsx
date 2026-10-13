// Control → Messages (Phase 2b step H): a pop-up on every signed-in session of the PCs, rooms or branches you pick
// (msg.exe on the PC). Each send is a job with a result per PC (shown / nobody signed in / no msg.exe), audited per PC
// with the text. Right: messages.send; "Confirm it's you" before it goes out.
import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { MessageSquare, Send, X } from 'lucide-react'
import { absoluteTime, relativeTime } from '@/lib/format'
import { countsText, jobPath, jobStatusView, type Job } from '@/lib/jobs'
import {
  DEFAULT_MINUTES,
  durationText,
  jobText,
  MAX_TEXT,
  messageError,
  MINUTE_CHOICES,
  normalizeMessage,
  recentMessages,
  sendMessage,
  senderLine,
  targetText,
  type TargetMode,
} from '@/lib/messages'
import { useAuth } from '@/lib/auth'
import { useTree } from '@/lib/queries'
import { Button } from '@/components/ui/button'
import { Card, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, ErrorState, PageHeader } from '@/components/ui/feedback'
import { Checkbox, Field, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { DevicePicker } from '@/components/device-picker'
import { RangeSwitch } from '@/components/data-usage'
import { ExportButton } from '@/components/export/export-button'

const MODES: { value: TargetMode; label: string }[] = [
  { value: 'devices', label: 'Pick PCs' },
  { value: 'rooms', label: 'Rooms' },
  { value: 'branches', label: 'Whole branches' },
]
const textareaCls =
  'min-h-28 w-full resize-y rounded-md border border-border-strong bg-surface px-2.5 py-2 text-base text-text placeholder:text-subtle transition-colors duration-[120ms] hover:border-muted focus-visible:border-ring dark:bg-surface-2 aria-[invalid=true]:border-crit-dot'

function PlacePicker({ mode, value, onChange }: { mode: 'branches' | 'rooms'; value: number[]; onChange: (ids: number[]) => void }) {
  const tree = useTree()
  const branches = useMemo(() => [...(tree.data ?? [])].sort((a, b) => a.name.localeCompare(b.name)), [tree.data])
  const chosen = new Set(value)
  const toggle = (id: number, on: boolean) => onChange(on ? [...new Set([...value, id])] : value.filter((x) => x !== id))
  if (tree.isError) return <ErrorState error={tree.error} onRetry={() => void tree.refetch()} />
  return (
    <div
      className="max-h-72 overflow-y-auto rounded-md border border-border p-3"
      role="group"
      aria-label={mode === 'branches' ? 'Branches' : 'Rooms'}
    >
      {tree.isLoading ? (
        <p className="text-sm text-muted">Loading…</p>
      ) : branches.length === 0 ? (
        <p className="text-sm text-muted">No branches you can see.</p>
      ) : mode === 'branches' ? (
        <div className="flex flex-col gap-2">
          {branches.map((b) => (
            <Checkbox
              key={b.id}
              checked={chosen.has(b.id)}
              onCheckedChange={(v) => toggle(b.id, v)}
              label={b.name}
              description={`${b.rooms.length} ${b.rooms.length === 1 ? 'room' : 'rooms'} · ${b.total} devices`}
            />
          ))}
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          {branches.map((b) => (
            <fieldset key={b.id} className="flex flex-col gap-2">
              <legend className="mb-1 text-xs font-medium uppercase tracking-[0.04em] text-muted">{b.name}</legend>
              {b.rooms.map((r) => (
                <Checkbox
                  key={r.id}
                  checked={chosen.has(r.id)}
                  onCheckedChange={(v) => toggle(r.id, v)}
                  label={r.name}
                  description={`${r.total} devices`}
                />
              ))}
              {b.rooms.length === 0 ? <p className="text-sm text-subtle">No rooms</p> : null}
            </fieldset>
          ))}
        </div>
      )}
    </div>
  )
}

function Preview({ text, minutes }: { text: string; minutes: number }) {
  const { user } = useAuth()
  const shown = normalizeMessage(text)
  return (
    <div className="flex flex-col gap-1.5">
      <span className="text-sm font-medium text-text">What the PC shows</span>
      <div className="max-w-md rounded-md border border-border-strong bg-surface shadow-pop" aria-label="Preview of the message">
        <div className="flex items-center justify-between border-b border-border px-3 py-1.5 text-xs text-muted">
          <span>Message from SYSTEM</span>
          <X className="size-3.5" aria-hidden />
        </div>
        <p className="min-h-12 whitespace-pre-wrap break-words px-3 py-3 text-sm text-text">
          {senderLine(user)} {shown || <span className="text-subtle">Your message appears here.</span>}
        </p>
        <div className="flex justify-end border-t border-border px-3 py-2">
          <span className="rounded-sm border border-border-strong px-4 py-0.5 text-xs text-text" aria-hidden>
            OK
          </span>
        </div>
      </div>
      <p className="text-xs text-subtle">
        {durationText(minutes)} Line breaks become spaces and double quotes become single quotes (Windows can't show them
        in this pop-up).
      </p>
    </div>
  )
}

function Compose() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const toast = useToast()
  const [mode, setMode] = useState<TargetMode>('devices')
  const [deviceIds, setDeviceIds] = useState<number[]>([])
  const [roomIds, setRoomIds] = useState<number[]>([])
  const [branchIds, setBranchIds] = useState<number[]>([])
  const [text, setText] = useState('')
  const [minutes, setMinutes] = useState(DEFAULT_MINUTES)
  const [error, setError] = useState<string | null>(null)
  const [touched, setTouched] = useState(false)

  const ids = mode === 'devices' ? deviceIds : mode === 'rooms' ? roomIds : branchIds
  const length = normalizeMessage(text).length
  const textError = touched ? messageError(text, minutes) : null

  const send = useMutation({
    mutationFn: () =>
      sendMessage({
        device_ids: mode === 'devices' ? deviceIds : [],
        room_ids: mode === 'rooms' ? roomIds : [],
        branch_ids: mode === 'branches' ? branchIds : [],
        text,
        minutes,
      }),
    onSuccess: (job) => {
      void qc.invalidateQueries({ queryKey: ['jobs'] })
      void qc.invalidateQueries({ queryKey: ['messages-recent'] })
      toast.success(`Message sent to ${job.counts.total} ${job.counts.total === 1 ? 'device' : 'devices'}`)
      navigate(jobPath(job.id))
    },
    onError: (e) => setError(e instanceof Error ? e.message : 'Something went wrong'),
  })

  function submit() {
    setTouched(true)
    setError(null)
    const bad = messageError(text, minutes)
    if (bad) return
    if (ids.length === 0) {
      setError(mode === 'devices' ? 'Pick at least one PC' : mode === 'rooms' ? 'Pick at least one room' : 'Pick at least one branch')
      return
    }
    send.mutate()
  }

  return (
    <Card>
      <CardHeader title="New message" description="Goes to every signed-in user of the PCs you pick, RDP sessions included." />
      <div className="flex flex-col gap-5 p-4">
        <div className="flex flex-col gap-2">
          <span className="text-sm font-medium text-text" aria-hidden>
            Send to
          </span>
          <div>
            <RangeSwitch label="Send to" value={mode} options={MODES} onChange={(v) => { setMode(v); setError(null) }} />
          </div>
          {mode === 'devices' ? (
            <DevicePicker right="messages.send" value={deviceIds} onChange={setDeviceIds} label="PCs" />
          ) : mode === 'rooms' ? (
            <PlacePicker mode="rooms" value={roomIds} onChange={setRoomIds} />
          ) : (
            <>
              <PlacePicker mode="branches" value={branchIds} onChange={setBranchIds} />
              <p className="text-xs text-subtle">A whole branch works when the whole branch is yours to manage; otherwise pick its rooms.</p>
            </>
          )}
        </div>

        <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
          <div className="flex flex-col gap-4">
            <Field label="Message" error={textError} help={`${length} / ${MAX_TEXT} characters`}>
              {(p) => (
                <textarea
                  {...p}
                  className={textareaCls}
                  value={text}
                  maxLength={MAX_TEXT * 2}
                  placeholder="e.g. The trading server restarts at 18:00. Please save your work."
                  onChange={(e) => setText(e.target.value)}
                  onBlur={() => setTouched(true)}
                />
              )}
            </Field>
            <Field label="Show for" className="max-w-48">
              {(p) => (
                <NativeSelect {...p} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
                  {MINUTE_CHOICES.map((m) => (
                    <option key={m} value={m}>
                      {m} {m === 1 ? 'minute' : 'minutes'}
                    </option>
                  ))}
                </NativeSelect>
              )}
            </Field>
          </div>
          <Preview text={text} minutes={minutes} />
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-4">
          <p className="text-sm text-muted" aria-live="polite">
            {targetText(mode, ids.length)}
          </p>
          <Button variant="primary" icon={<Send />} onClick={submit} loading={send.isPending}>
            Send message
          </Button>
        </div>
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </div>
    </Card>
  )
}

export function MessagesPage() {
  const navigate = useNavigate()
  const q = useQuery({ queryKey: ['messages-recent'], queryFn: recentMessages, refetchInterval: 15_000 })

  const cols: Column<Job>[] = [
    {
      key: 'when',
      header: 'Sent',
      sort: (j) => j.created_at,
      cell: (j) => (
        <Tooltip content={absoluteTime(j.created_at)}>
          <span className="text-muted">{relativeTime(j.created_at)}</span>
        </Tooltip>
      ),
    },
    {
      key: 'text',
      header: 'Message',
      fill: true,
      className: 'min-w-48',
      cell: (j) => (
        <span className="block truncate text-text" title={jobText(j)}>
          {jobText(j)}
        </span>
      ),
    },
    {
      key: 'to',
      header: 'To',
      hideBelow: 'md',
      // One line, cut with "…" (it wrapped a PC name into three lines); the message keeps the flexible width.
      cell: (j) => (
        <span className="block max-w-[14rem] truncate text-muted" title={j.devices_label}>
          {j.devices_label}
        </span>
      ),
    },
    { key: 'by', header: 'By', hideBelow: 'lg', sort: (j) => j.created_by, cell: (j) => j.created_by },
    {
      key: 'result',
      header: 'Result',
      cell: (j) => (
        <span className="flex flex-col items-start gap-0.5">
          <StatusBadge status={jobStatusView(j)} />
          <span className="text-xs text-subtle">{countsText(j.counts)}</span>
        </span>
      ),
    },
  ]

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Messages to PCs"
        description="A pop-up on the screens of the PCs you pick. Each PC's result is on the Jobs page."
        actions={<ExportButton page="messages" />}
      />
      <div className="flex flex-col gap-4">
        <Compose />
        <Card>
          <CardHeader title="Recent messages" description="The last 20 you can see" />
          {q.isError ? (
            <ErrorState error={q.error} onRetry={() => void q.refetch()} />
          ) : (
            <DataTable
              caption="Recent messages"
              rows={q.data?.items}
              loading={q.isLoading}
              columns={cols}
              rowKey={(j) => j.id}
              onRowClick={(j) => navigate(jobPath(j.id))}
              empty={
                <EmptyState icon={<MessageSquare />} title="No messages yet">
                  Messages you send appear here with their result on each PC.
                </EmptyState>
              }
            />
          )}
        </Card>
      </div>
    </div>
  )
}
