// "Update to latest" next to the Agent version on a device's Status card (request 146): when the PC runs an older PC
// Helper than the one new installs get, an admin can update it right now after a warning and typing "update". The
// backend picks the way (the PC's updater, or Repair PC Helper), warns the people at the PC first and audits it.
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Rocket } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { jobPath } from '@/lib/power'
import { isStepUpCancelled } from '@/lib/step-up'
import type { DeviceDetail } from '@/lib/types'
import {
  UPDATE_WARNING_LINES,
  UPDATE_WAY_TEXT,
  canUpdateToLatest,
  updateConfirmed,
  updateToLatestApi,
  type UpdatePlan,
  type UpdateResult,
} from '@/lib/update-to-latest'
import { Button, ButtonLink } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Banner } from '@/components/ui/feedback'
import { Checkbox, Field, Input } from '@/components/ui/form'
import { useToast } from '@/components/ui/toast'

type Dev = Pick<DeviceDetail, 'id' | 'hostname'>

export function UpdateToLatest({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const [open, setOpen] = useState(false)
  const allowed = canUpdateToLatest(d, can)
  const plan = useQuery({
    queryKey: ['update-to-latest', d.id, d.agent_version],
    queryFn: () => updateToLatestApi.plan(d.id),
    enabled: allowed,
    staleTime: 30_000,
  })
  if (!allowed || !plan.data?.outdated) return null
  const p = plan.data
  // Can't run now (PC off, no remote link): one quiet line instead of a greyed-out button with a note under it.
  if (!p.can_update) {
    return (
      <span className="block text-xs text-subtle" data-testid="update-to-latest-later">
        {p.target_version ? `${p.target_version} available` : 'A newer version is available'}
        {p.blocker ? ` · ${p.blocker}` : ''}
      </span>
    )
  }
  return (
    <>
      <Button size="sm" icon={<Rocket />} onClick={() => setOpen(true)}>
        Update to latest{p.target_version ? ` (${p.target_version})` : ''}
      </Button>
      {open ? <UpdateToLatestDialog d={d} plan={p} onClose={() => setOpen(false)} /> : null}
    </>
  )
}

export function UpdateToLatestDialog({ d, plan, onClose }: { d: Dev; plan: UpdatePlan; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [typed, setTyped] = useState('')
  const [anyway, setAnyway] = useState(false)
  const [result, setResult] = useState<UpdateResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const run = useMutation({
    mutationFn: () => updateToLatestApi.run(d.id, !!plan.held),
    onSuccess: (r) => {
      setResult(r)
      setError(null)
      toast.success(`Updating PC Helper on ${d.hostname}`)
      void qc.invalidateQueries({ queryKey: ['jobs'] })
      void qc.invalidateQueries({ queryKey: ['update-to-latest', d.id] })
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(e instanceof Error ? e.message : 'Could not start the update')
    },
  })
  const ok = updateConfirmed(typed) && (!plan.held || anyway)
  const footer = result ? (
    <>
      {result.job_id !== null ? (
        <ButtonLink to={jobPath(result.job_id)} variant="secondary">
          Open the job
        </ButtonLink>
      ) : null}
      <Button variant="primary" onClick={onClose}>
        Close
      </Button>
    </>
  ) : (
    <>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" icon={<Rocket />} disabled={!ok} loading={run.isPending} onClick={() => run.mutate()}>
        Update now
      </Button>
    </>
  )
  return (
    <Dialog open onOpenChange={(v) => !v && onClose()} title={`Update PC Helper on ${d.hostname}?`} footer={footer}>
      <div className="flex flex-col gap-3">
        {result ? (
          <>
            <Banner kind="ok" title="Started">
              {result.message}
            </Banner>
            {!result.warning_sent ? (
              <Banner kind="warn" title="The people at the PC were not told">
                {result.warning_note}. The update was not stopped.
              </Banner>
            ) : null}
            {result.market_hours_overridden ? (
              <p className="text-sm text-muted">The market is open: this trading PC was updated now on your request, and the audit log says so.</p>
            ) : null}
            <p className="text-sm text-muted">The device page shows the new PC Helper version after the PC’s next report.</p>
          </>
        ) : (
          <>
            <p className="text-base">
              <span className="text-muted">Now:</span> <strong>{plan.current_version ?? 'unknown'}</strong>
              <span className="mx-2 text-subtle">to</span>
              <strong>{plan.target_version}</strong>
            </p>
            <Banner kind="warn" title="Read this first">
              {/* The banner puts its text in a paragraph: only inline elements inside. */}
              {UPDATE_WARNING_LINES.map((l) => (
                <span key={l} className="block">
                  {l}
                </span>
              ))}
              {plan.market_hours ? (
                <span className="mt-2 block font-medium">The market is open and this is a trading PC. It will update now anyway.</span>
              ) : null}
            </Banner>
            {plan.held ? (
              <Banner kind="warn" title="Updates are on hold for this PC">
                {plan.held}. Update it anyway only if you know why it was held.
              </Banner>
            ) : null}
            {plan.path ? <p className="text-sm text-muted">{UPDATE_WAY_TEXT[plan.path]}</p> : null}
            {plan.held ? <Checkbox checked={anyway} onCheckedChange={setAnyway} label="Update it anyway" /> : null}
            <Field label="Type update to confirm">
              {(p) => <Input {...p} value={typed} autoComplete="off" onChange={(e) => setTyped(e.target.value)} />}
            </Field>
          </>
        )}
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}
