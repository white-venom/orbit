// PC placement (wrong room / wrong role) for one PC: the chip on the device page and the dialog it opens (also used by
// the Placement page). Summary first, the evidence in plain English, then the actions.
import { useState, type ReactNode } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, ArrowRightLeft, BellOff, CheckCircle2, History, MapPinCheck, RefreshCw, Undo2 } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { useTree } from '@/lib/queries'
import { absoluteTime, relativeTime } from '@/lib/format'
import {
  historyLabel,
  placementApi,
  placementView,
  SNOOZE_CHOICES,
  splitEvidence,
  useDevicePlacement,
  useDevicePlacementChip,
  type PlacementDetail,
  type PlacementEvidence,
} from '@/lib/placement'
import { Dialog } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { ErrorState, Skeleton } from '@/components/ui/feedback'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { cn } from '@/lib/utils'

export const PLACED_BY_HAND = 'Placed by hand'

type Mode = null | 'move-back' | 'change' | 'snooze' | 'accept'

const errText = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback)

function EvidenceList({ items, against }: { items: PlacementEvidence[]; against: boolean }) {
  if (items.length === 0) return null
  return (
    <ul className="flex flex-col gap-1.5">
      {items.map((e, i) => (
        <li key={`${e.signal}-${i}`} className="flex items-start gap-2 text-sm">
          {against ? (
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warn" aria-label="Says it moved" />
          ) : (
            <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-ok" aria-label="Says it is in place" />
          )}
          <span className="min-w-0 break-words">{e.text}</span>
        </li>
      ))}
    </ul>
  )
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-xs font-medium uppercase tracking-[0.04em] text-subtle">{title}</h3>
      {children}
    </section>
  )
}

/** "Belongs to · Seen in · Since" in one wrapping line. */
function Facts({ p }: { p: PlacementDetail }) {
  const items: [string, ReactNode][] = [['Belongs to', p.assigned_room ?? 'No room']]
  if (p.room_status !== 'ok' && p.room_status !== 'unknown')
    items.push(['Seen in', p.seen_room ?? 'Unknown room'])
  if (p.since)
    items.push([
      'Since',
      <Tooltip key="since" content={absoluteTime(p.since)}>
        <span>{relativeTime(p.since)}</span>
      </Tooltip>,
    ])
  if (p.last_checked_at) items.push(['Checked', relativeTime(p.last_checked_at)])
  return (
    <dl className="flex flex-wrap gap-x-5 gap-y-1 text-sm">
      {items.map(([k, v]) => (
        <div key={k} className="flex min-w-0 gap-1.5">
          <dt className="text-muted">{k}</dt>
          <dd className="min-w-0 truncate font-medium">{v}</dd>
        </div>
      ))}
    </dl>
  )
}

export function PlacementDialog({ deviceId, title, onClose }: { deviceId: number; title?: string; onClose: () => void }) {
  const q = useDevicePlacement(deviceId)
  const p = q.data
  return (
    <Dialog
      open
      size="detail"
      onOpenChange={(v) => !v && onClose()}
      title={title ?? (p ? p.alias || p.hostname : 'Placement')}
      description={p ? p.headline : undefined}
      footer={<Button onClick={onClose}>Close</Button>}
    >
      {p ? (
        <PlacementBody p={p} />
      ) : q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <div className="flex flex-col gap-2">
          <Skeleton className="w-2/3" />
          <Skeleton />
          <Skeleton className="w-1/2" />
        </div>
      )}
    </Dialog>
  )
}

function PlacementBody({ p }: { p: PlacementDetail }) {
  const qc = useQueryClient()
  const toast = useToast()
  const tree = useTree()
  const [mode, setMode] = useState<Mode>(null)
  const [note, setNote] = useState('')
  const [room, setRoom] = useState('')
  const [hours, setHours] = useState(SNOOZE_CHOICES[1].hours)
  const [reason, setReason] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [showHistory, setShowHistory] = useState(false)
  const { against, support } = splitEvidence(p.evidence)
  const attention = p.status !== 'ok' && p.status !== 'unknown'

  const done = (data: PlacementDetail, message: string) => {
    qc.setQueryData(['placement', 'device', p.device_id], data)
    void qc.invalidateQueries({ queryKey: ['placement'] })
    void qc.invalidateQueries({ queryKey: ['device', p.device_id] })
    void qc.invalidateQueries({ queryKey: ['devices'] })
    void qc.invalidateQueries({ queryKey: ['tree'] })
    void qc.invalidateQueries({ queryKey: ['alerts'] })
    toast.success(message)
    setMode(null)
    setNote('')
    setReason('')
    setError(null)
  }
  const m = useMutation({
    mutationFn: async (action: Exclude<Mode, null> | 'check' | 'unsnooze' | 'keep' | 'unkeep') => {
      switch (action) {
        case 'check':
          return [await placementApi.evaluate(p.device_id), 'Checked again'] as const
        case 'move-back':
          return [await placementApi.moveBack(p.device_id, note.trim()), 'Move-back noted'] as const
        case 'change':
          return [await placementApi.changeRoom(p.device_id, Number(room), note.trim()), 'Room changed'] as const
        case 'snooze':
          return [await placementApi.snooze(p.device_id, hours, reason.trim()), 'Allowed for a while'] as const
        case 'unsnooze':
          return [await placementApi.snooze(p.device_id, 0, ''), 'Alerts are back on'] as const
        case 'keep':
          return [await placementApi.keepInRoom(p.device_id, true), 'Kept in this room'] as const
        case 'unkeep':
          return [await placementApi.keepInRoom(p.device_id, false), 'Placement by IP is back on for this PC'] as const
        case 'accept':
          return [await placementApi.rebaseline(p.device_id, note.trim()), 'New position accepted'] as const
      }
    },
    onSuccess: ([data, message]) => done(data, message),
    onError: (e) => setError(errText(e, 'Could not save')),
  })

  const rooms = (tree.data ?? []).flatMap((b) => b.rooms.map((r) => ({ id: r.id, label: `${b.name} → ${r.name}`, branch: b.name })))

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={placementView(p.status, p.snoozed)} />
          {p.keep_in_room ? <StatusBadge status={{ kind: 'info', label: PLACED_BY_HAND }} /> : null}
          {p.snoozed && p.status !== 'ok' ? <StatusBadge status={placementView(p.status)} /> : null}
          {p.room_status === 'possible_move' && p.status === 'role_misuse' ? (
            <StatusBadge status={placementView('possible_move')} />
          ) : null}
          {p.room_status === 'moved' && p.status === 'role_misuse' ? <StatusBadge status={placementView('moved')} /> : null}
        </div>
        <Facts p={p} />
        {p.keep_in_room ? (
          <p className="rounded-md bg-info-soft px-3 py-2 text-sm text-text">
            Kept in {p.assigned_room ?? 'its room'} by hand{p.keep_in_room_by ? ` by ${p.keep_in_room_by}` : ''}. Its IP address
            never makes it “wrong room”; the wrong-role check still runs.
          </p>
        ) : null}
        {p.snoozed && p.snooze_until ? (
          <p className="rounded-md bg-info-soft px-3 py-2 text-sm text-text">
            Allowed until {absoluteTime(p.snooze_until)}
            {p.snoozed_by ? ` by ${p.snoozed_by}` : ''}
            {p.snooze_reason ? `: ${p.snooze_reason}` : ''}. No alerts until then.
          </p>
        ) : null}
        {p.move_back_requested_at ? (
          <p className="rounded-md bg-surface-2 px-3 py-2 text-sm text-muted">
            Move-back asked {relativeTime(p.move_back_requested_at)}
            {p.move_back_requested_by ? ` by ${p.move_back_requested_by}` : ''}. It clears when the PC is seen in its room.
          </p>
        ) : null}
      </div>

      {p.role.length > 0 ? (
        <Section title="Role">
          {p.role_text ? <p className="text-sm font-medium text-crit">{p.role_text}</p> : null}
          <EvidenceList items={p.role} against={p.status === 'role_misuse'} />
          {!p.role_check_active && p.status !== 'role_misuse' ? (
            <p className="text-xs text-subtle">Not flagged yet: mark the trading rooms on the Locations page first.</p>
          ) : null}
        </Section>
      ) : null}

      <Section title="Why Orbit thinks so">
        {against.length + support.length === 0 ? (
          <p className="text-sm text-muted">
            {p.last_checked_at
              ? 'No room signal yet. Add IP ranges to rooms, or link the room switch, so Orbit can tell rooms apart.'
              : 'Not checked yet. Orbit checks every PC every 5 minutes.'}
          </p>
        ) : (
          <>
            <EvidenceList items={against} against />
            <EvidenceList items={support} against={false} />
          </>
        )}
      </Section>

      {p.can_manage ? (
        <Section title="What to do">
          <div className="flex flex-wrap gap-2">
            {attention && p.room_status !== 'ok' ? (
              <Button size="sm" variant={mode === 'move-back' ? 'primary' : 'secondary'} icon={<Undo2 />} onClick={() => setMode('move-back')}>
                Move it back
              </Button>
            ) : null}
            <Button size="sm" variant={mode === 'change' ? 'primary' : 'secondary'} icon={<ArrowRightLeft />} onClick={() => setMode('change')}>
              Change its room
            </Button>
            {p.snoozed ? (
              <Button size="sm" icon={<BellOff />} loading={m.isPending && m.variables === 'unsnooze'} onClick={() => m.mutate('unsnooze')}>
                End "allowed"
              </Button>
            ) : (
              <Button size="sm" variant={mode === 'snooze' ? 'primary' : 'secondary'} icon={<BellOff />} onClick={() => setMode('snooze')}>
                Allow for a while
              </Button>
            )}
            {p.room_status !== 'ok' ? (
              <Button size="sm" variant={mode === 'accept' ? 'primary' : 'secondary'} icon={<MapPinCheck />} onClick={() => setMode('accept')}>
                Accept new position
              </Button>
            ) : null}
            <Button
              size="sm"
              variant="secondary"
              icon={<MapPinCheck />}
              loading={m.isPending && (m.variables === 'keep' || m.variables === 'unkeep')}
              onClick={() => m.mutate(p.keep_in_room ? 'unkeep' : 'keep')}
            >
              {p.keep_in_room ? 'Stop keeping in this room' : 'Keep in this room'}
            </Button>
            <Button size="sm" variant="ghost" icon={<RefreshCw />} loading={m.isPending && m.variables === 'check'} onClick={() => m.mutate('check')}>
              Check now
            </Button>
          </div>

          {mode ? (
            <form
              className="flex flex-col gap-3 rounded-md border border-border p-3"
              onSubmit={(e) => {
                e.preventDefault()
                setError(null)
                if (mode === 'change' && !room) return setError('Choose the room')
                if (mode === 'snooze' && !reason.trim()) return setError('Say why it may stay like this')
                m.mutate(mode)
              }}
            >
              {mode === 'move-back' ? (
                <p className="text-sm text-muted">
                  Noted on the PC. Someone moves it back to {p.assigned_room ?? 'its room'}; the warning clears by itself when Orbit
                  sees it there.
                </p>
              ) : null}
              {mode === 'accept' ? (
                <p className="text-sm text-muted">
                  The PC stays in {p.assigned_room ?? 'its room'}. Its new desk, port, monitors and gateway become normal. An
                  address in another room's range still counts: then use “Change its room”.
                </p>
              ) : null}
              {mode === 'change' ? (
                <Field label="New room" help="The PC belongs to this room from now on; where it is now becomes normal.">
                  {(fp) => (
                    <NativeSelect {...fp} value={room} onChange={(e) => setRoom(e.target.value)}>
                      <option value="">Choose a room…</option>
                      {rooms.map((r) => (
                        <option key={r.id} value={r.id} disabled={r.id === p.assigned_room_id}>
                          {r.label}
                          {r.id === p.seen_room_id ? ' (seen here)' : ''}
                        </option>
                      ))}
                    </NativeSelect>
                  )}
                </Field>
              ) : null}
              {mode === 'snooze' ? (
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-[10rem_1fr]">
                  <Field label="For">
                    {(fp) => (
                      <NativeSelect {...fp} value={hours} onChange={(e) => setHours(Number(e.target.value))}>
                        {SNOOZE_CHOICES.map((c) => (
                          <option key={c.hours} value={c.hours}>
                            {c.label}
                          </option>
                        ))}
                      </NativeSelect>
                    )}
                  </Field>
                  <Field label="Reason">
                    {(fp) => (
                      <Input {...fp} value={reason} maxLength={200} placeholder="Desk swap this week" onChange={(e) => setReason(e.target.value)} />
                    )}
                  </Field>
                </div>
              ) : null}
              {mode !== 'snooze' ? (
                <Field label="Note (optional)">
                  {(fp) => <Input {...fp} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />}
                </Field>
              ) : null}
              {error ? (
                <p role="alert" className="text-sm text-crit">
                  {error}
                </p>
              ) : null}
              <div className="flex flex-wrap justify-end gap-2">
                <Button size="sm" variant="ghost" onClick={() => setMode(null)}>
                  Cancel
                </Button>
                <Button size="sm" type="submit" variant="primary" loading={m.isPending && m.variables === mode}>
                  {mode === 'move-back'
                    ? 'Ask to move it back'
                    : mode === 'change'
                      ? 'Change room'
                      : mode === 'snooze'
                        ? 'Allow'
                        : 'Accept position'}
                </Button>
              </div>
            </form>
          ) : error ? (
            <p role="alert" className="text-sm text-crit">
              {error}
            </p>
          ) : null}
        </Section>
      ) : null}

      {p.history.length > 0 ? (
        <Section title="History">
          <button
            type="button"
            className="flex items-center gap-1.5 self-start text-sm text-link hover:underline"
            aria-expanded={showHistory}
            onClick={() => setShowHistory((v) => !v)}
          >
            <History className="size-4" aria-hidden />
            {showHistory ? 'Hide history' : `Show history (${p.history.length})`}
          </button>
          {showHistory ? (
            <ol className="flex flex-col divide-y divide-border rounded-md border border-border">
              {p.history.slice(0, 20).map((h) => (
                <li key={h.id} className="flex flex-col gap-0.5 px-3 py-2 text-sm">
                  <span className="flex flex-wrap items-baseline gap-x-2">
                    <span className="font-medium">{historyLabel(h.kind)}</span>
                    <Tooltip content={absoluteTime(h.at)}>
                      <span className="text-xs text-subtle">{relativeTime(h.at)}</span>
                    </Tooltip>
                    {h.by_user ? <span className="text-xs text-subtle">by {h.by_user}</span> : null}
                  </span>
                  {h.note ? <span className="break-words text-muted">{h.note}</span> : null}
                </li>
              ))}
            </ol>
          ) : null}
        </Section>
      ) : null}
    </div>
  )
}

/** The small Placement chip on a device page; a click opens the dialog. Hidden without the right or before a check. */
export function PlacementChip({ deviceId, className }: { deviceId: number; className?: string }) {
  const { can } = useAuth()
  const allowed = can('placement.view')
  const q = useDevicePlacementChip(deviceId, allowed)
  const [open, setOpen] = useState(false)
  const p = q.data
  if (!allowed || !p || !p.last_checked_at) return null
  const view = placementView(p.status, p.snoozed)
  return (
    <>
      <Tooltip content={p.headline}>
        <button
          type="button"
          className={cn('inline-flex rounded-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring', className)}
          aria-label={`Placement: ${view.label}. Show details`}
          onClick={() => setOpen(true)}
        >
          <StatusBadge status={{ kind: view.kind, label: `Placement: ${view.label}` }} />
        </button>
      </Tooltip>
      {p.keep_in_room ? <StatusBadge status={{ kind: 'info', label: PLACED_BY_HAND }} /> : null}
      {open ? <PlacementDialog deviceId={deviceId} onClose={() => setOpen(false)} /> : null}
    </>
  )
}
