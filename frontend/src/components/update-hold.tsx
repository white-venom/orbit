// "Hold PC Helper updates" on a device's Status card: a quiet line when the PC is held (with Clear), and a small link to
// hold it (until a date, or until the PC restarts). devices.manage only; the server audits both.
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { PauseCircle } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { isStepUpCancelled } from '@/lib/step-up'
import type { DeviceDetail } from '@/lib/types'
import { canHoldUpdates, holdDateRange, updateHoldApi, type HoldMode } from '@/lib/update-hold'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Field, Input } from '@/components/ui/form'
import { useToast } from '@/components/ui/toast'

export function UpdateHold({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const [open, setOpen] = useState(false)
  const allowed = canHoldUpdates(d, can)
  const hold = useQuery({
    queryKey: ['update-hold', d.id],
    queryFn: () => updateHoldApi.get(d.id),
    enabled: allowed,
    staleTime: 30_000,
  })
  const clear = useMutation({
    mutationFn: () => updateHoldApi.clear(d.id),
    onSuccess: () => {
      toast.success(`PC Helper updates are on again for ${d.hostname}`)
      void qc.invalidateQueries({ queryKey: ['update-hold', d.id] })
      void qc.invalidateQueries({ queryKey: ['update-to-latest', d.id] })
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not clear the hold')
    },
  })
  if (!allowed || !hold.data) return null
  return (
    <>
      {hold.data.held ? (
        <span className="inline-flex flex-wrap items-center gap-2 text-xs text-warn" data-testid="update-hold-held">
          <PauseCircle className="size-3.5" aria-hidden />
          {hold.data.text}
          <Button size="sm" variant="ghost" loading={clear.isPending} onClick={() => clear.mutate()}>
            Clear hold
          </Button>
        </span>
      ) : (
        <Button size="sm" variant="ghost" icon={<PauseCircle />} onClick={() => setOpen(true)}>
          Hold updates
        </Button>
      )}
      {open ? <HoldDialog d={d} onClose={() => setOpen(false)} /> : null}
    </>
  )
}

function HoldDialog({ d, onClose }: { d: DeviceDetail; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const range = holdDateRange()
  const [mode, setMode] = useState<HoldMode>('restart')
  const [until, setUntil] = useState(range.min)
  const [reason, setReason] = useState('')
  const [error, setError] = useState<string | null>(null)
  const save = useMutation({
    mutationFn: () => updateHoldApi.set(d.id, mode, reason.trim(), mode === 'date' ? until : undefined),
    onSuccess: () => {
      toast.success(`PC Helper updates are on hold for ${d.hostname}`)
      void qc.invalidateQueries({ queryKey: ['update-hold', d.id] })
      void qc.invalidateQueries({ queryKey: ['update-to-latest', d.id] })
      onClose()
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(e instanceof Error ? e.message : 'Could not hold the updates')
    },
  })
  const footer = (
    <>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={save.isPending} disabled={mode === 'date' && !until} onClick={() => save.mutate()}>
        Hold updates
      </Button>
    </>
  )
  return (
    <Dialog open onOpenChange={(v) => !v && onClose()} title={`Hold PC Helper updates on ${d.hostname}?`} footer={footer}>
      <div className="flex flex-col gap-3">
        <p className="text-sm text-muted">
          A held PC gets no automatic update and no Install / update PC Helper. Update to latest asks you to confirm first.
        </p>
        <fieldset className="flex flex-col gap-2">
          <legend className="sr-only">How long</legend>
          <label className="flex items-center gap-2 text-sm">
            <input type="radio" name="hold-mode" checked={mode === 'restart'} onChange={() => setMode('restart')} />
            Until the PC restarts
          </label>
          <label className="flex items-center gap-2 text-sm">
            <input type="radio" name="hold-mode" checked={mode === 'date'} onChange={() => setMode('date')} />
            Until a date
          </label>
        </fieldset>
        {mode === 'date' ? (
          <Field label="Hold until">
            {(p) => <Input {...p} type="date" min={range.min} max={range.max} value={until} onChange={(e) => setUntil(e.target.value)} />}
          </Field>
        ) : null}
        <Field label="Why (optional)">
          {(p) => <Input {...p} value={reason} maxLength={120} autoComplete="off" onChange={(e) => setReason(e.target.value)} />}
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
