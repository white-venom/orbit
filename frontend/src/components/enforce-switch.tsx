// "Enforce the blocks on this PC" (user, 23 Oct 2026): every PC reports only by default. A profile's Enforce settings
// enforce only on a PC switched on here (super admins, after "Confirm it's you"; audited; optional end).
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ShieldBan } from 'lucide-react'
import { absoluteTime } from '@/lib/format'
import { isStepUpCancelled } from '@/lib/step-up'
import { restrictionsApi, type CatalogSetting, type DeviceRestrictions, type EnforceState } from '@/lib/restrictions'
import { Button } from '@/components/ui/button'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Field, Input } from '@/components/ui/form'
import { useToast } from '@/components/ui/toast'

const labelOf = (catalog: CatalogSetting[] | undefined, key: string) => catalog?.find((c) => c.key === key)?.label ?? key

export function EnforceSwitch({
  r,
  e,
  catalog,
  onDone,
}: {
  r: DeviceRestrictions
  e: EnforceState
  catalog: CatalogSetting[] | undefined
  onDone: () => void
}) {
  const toast = useToast()
  const [asking, setAsking] = useState(false)
  const [ending, setEnding] = useState(false)
  const held = e.held.map((k) => labelOf(catalog, k))
  const off = useMutation({
    mutationFn: () => restrictionsApi.endEnforce(r.device_id),
    onSuccess: () => {
      setEnding(false)
      onDone()
      toast.success(`${r.hostname} reports only now (at its next check, within 15 minutes)`)
    },
    onError: (err) => {
      if (!isStepUpCancelled(err)) toast.error(err instanceof Error ? err.message : 'Something went wrong')
    },
  })
  return (
    <section aria-label="Enforce on this PC" className="flex flex-wrap items-start justify-between gap-3 rounded-md border border-border px-3 py-2">
      <div className="min-w-0 text-sm">
        <p className="font-medium text-text">{e.on ? 'Blocks enforced on this PC' : 'Report only'}</p>
        <p className="text-xs text-subtle">
          {e.on
            ? `Switched on by ${e.set_by ?? '?'}${e.set_at ? ` on ${absoluteTime(e.set_at)}` : ''}${e.until ? `, until ${absoluteTime(e.until)}` : ''}${e.reason ? `: ${e.reason}` : ''}`
            : 'This PC only reports what would be blocked. Nothing is blocked.'}
        </p>
        {held.length ? (
          <p className="text-xs text-subtle">
            {e.on ? 'Enforced: ' : 'Would enforce when switched on: '}
            {held.join(', ')}
          </p>
        ) : null}
      </div>
      <label className="flex items-center gap-2 text-sm text-text">
        <input
          type="checkbox"
          role="switch"
          aria-checked={e.on}
          checked={e.on}
          disabled={!r.can_enforce || off.isPending}
          onChange={() => (e.on ? setEnding(true) : setAsking(true))}
        />
        Enforce the blocks on this PC
      </label>
      {asking ? <EnforceDialog r={r} held={held} onClose={() => setAsking(false)} onDone={onDone} /> : null}
      <ConfirmDialog
        open={ending}
        onOpenChange={(v) => !v && setEnding(false)}
        title={`Stop enforcing on ${r.hostname}?`}
        body="The PC reports only again: nothing is blocked. It picks this up at its next check."
        confirmLabel="Report only"
        loading={off.isPending}
        onConfirm={() => off.mutate()}
      />
    </section>
  )
}

function EnforceDialog({
  r,
  held,
  onClose,
  onDone,
}: {
  r: DeviceRestrictions
  held: string[]
  onClose: () => void
  onDone: () => void
}) {
  const toast = useToast()
  const [reason, setReason] = useState('')
  const [until, setUntil] = useState('')
  const [touched, setTouched] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const reasonError = touched && reason.trim().length < 3 ? 'Say why (at least 3 characters)' : null
  const go = useMutation({
    mutationFn: () =>
      restrictionsApi.setEnforce(r.device_id, { reason: reason.trim(), until: until ? new Date(until).toISOString() : null }),
    onSuccess: () => {
      onDone()
      onClose()
      toast.success(`Blocks enforced on ${r.hostname} (at its next check, within 15 minutes)`)
    },
    onError: (err) => {
      if (!isStepUpCancelled(err)) setError(err instanceof Error ? err.message : 'Could not switch it on')
    },
  })
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Enforce the blocks on ${r.hostname}`}
      description={held.length ? `These settings will block: ${held.join(', ')}.` : 'Its profile has no Enforce setting now.'}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            icon={<ShieldBan />}
            loading={go.isPending}
            onClick={() => {
              setTouched(true)
              if (reason.trim().length >= 3) go.mutate()
            }}
          >
            Enforce
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field label="Reason" error={reasonError} help="Kept in the audit log.">
          {(p) => (
            <Input
              {...p}
              value={reason}
              maxLength={500}
              placeholder="e.g. Pilot PC, asked by IT"
              onChange={(ev) => setReason(ev.target.value)}
              onBlur={() => setTouched(true)}
            />
          )}
        </Field>
        <Field label="Until (optional)" help="Empty: until someone switches it off.">
          {(p) => <Input {...p} type="datetime-local" value={until} onChange={(ev) => setUntil(ev.target.value)} />}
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


/** The profile editor's "Enforced on: N PCs": every PC that gets this profile, with its switch. */
export function EnforcedOn({ profileId }: { profileId: number }) {
  const qc = useQueryClient()
  const toast = useToast()
  const q = useQuery({ queryKey: ['restrictions', 'enforce', profileId], queryFn: () => restrictionsApi.enforceList(profileId) })
  const [reason, setReason] = useState('')
  const flip = useMutation({
    mutationFn: (e: EnforceState) =>
      e.on ? restrictionsApi.endEnforce(e.device_id) : restrictionsApi.setEnforce(e.device_id, { reason: reason.trim() }),
    onSuccess: (e) => {
      void qc.invalidateQueries({ queryKey: ['restrictions'] })
      toast.success(e.on ? `Blocks enforced on ${e.hostname}` : `${e.hostname} reports only now`)
    },
    onError: (err) => {
      if (!isStepUpCancelled(err)) toast.error(err instanceof Error ? err.message : 'Something went wrong')
    },
  })
  const items = q.data?.items ?? []
  const on = items.filter((e) => e.on).length
  return (
    <section aria-label="Enforced on" className="flex flex-col gap-2">
      <h3 className="text-sm font-medium text-text">
        Enforced on: {on} PC{on === 1 ? '' : 's'}
        <span className="font-normal text-subtle"> of {items.length} with this profile</span>
      </h3>
      {items.length ? (
        <>
          <Field label="Reason for switching a PC on" help="Kept in the audit log. Switching off needs no reason.">
            {(p) => <Input {...p} value={reason} maxLength={500} onChange={(ev) => setReason(ev.target.value)} />}
          </Field>
          <ul className="flex max-h-48 flex-col divide-y divide-border overflow-auto rounded-md border border-border">
            {items.map((e) => (
              <li key={e.device_id} className="flex items-center justify-between gap-2 px-3 py-1.5 text-sm">
                <span className="text-text">{e.hostname}</span>
                <label className="flex items-center gap-2 text-xs text-subtle">
                  <input
                    type="checkbox"
                    role="switch"
                    aria-label={`Enforce on ${e.hostname}`}
                    checked={e.on}
                    disabled={flip.isPending || (!e.on && reason.trim().length < 3)}
                    onChange={() => flip.mutate(e)}
                  />
                  {e.on ? 'Enforce' : 'Report only'}
                </label>
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </section>
  )
}