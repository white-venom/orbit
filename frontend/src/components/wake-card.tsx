// Wake-on-LAN (queue item T10): the device page's "Wake from sleep" card (can Orbit wake this PC again after a Sleep,
// why not, and the fix) and the "Fix wake settings" dialog (also opened from the Power menu).
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Wrench } from 'lucide-react'
import type { DeviceDetail } from '@/lib/types'
import { useAuth } from '@/lib/auth'
import { absoluteTime, relativeTime } from '@/lib/format'
import { jobPath, usePowerInfo, type PowerJob } from '@/lib/power'
import {
  canFixWake,
  fixWakeReady,
  FIX_WAKE_TEXT,
  NETWORK_DROP_TEXT,
  offersHibernateFix,
  sendersText,
  sleepKindLabel,
  wakeApi,
  wakeCheckStatus,
  wakeStatus,
  type WakeReadiness,
} from '@/lib/wake'
import { Button, ButtonLink } from '@/components/ui/button'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Dialog } from '@/components/ui/dialog'
import { Banner, KeyValue, Skeleton } from '@/components/ui/feedback'
import { Checkbox } from '@/components/ui/form'
import { StatusBadge, StatusDot } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'

/** The "Wake from sleep" card on the device page Overview (PCs and servers with the agent). */
export function WakeCard({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const [fixing, setFixing] = useState(false)
  const w = d.wake
  if (!w) return null
  const fixAllowed = w.fixable && canFixWake(d, can)
  return (
    <Card>
      <CardHeader
        title="Wake from sleep"
        description="Can Orbit wake this PC again after it was put to sleep?"
        actions={<StatusBadge status={wakeStatus[w.state]} />}
      />
      <CardBody className="flex flex-col gap-3">
        <p className="text-sm text-text">
          {w.reason}.{w.fix ? <span className="text-muted"> {w.fix}.</span> : null}
        </p>
        {w.checks.length > 0 ? (
          // A list, not label / value columns: the labels are long and phones have no room for two columns.
          <ul className="flex flex-col gap-2" aria-label="Wake checks">
            {w.checks.map((c) => (
              <li key={c.key} className="flex items-start gap-2 text-sm">
                <StatusDot status={wakeCheckStatus[c.state]} className="mt-1.5" />
                <span className="min-w-0 break-words">
                  <span className="text-muted">{c.label}: </span>
                  {c.text}
                </span>
              </li>
            ))}
          </ul>
        ) : null}
        <WakeHistory w={w} />
        {w.notes.length > 0 ? (
          <ul className="list-inside list-disc text-xs text-subtle">
            {w.notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        ) : null}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs text-subtle">
            {w.as_of ? <span title={absoluteTime(w.as_of)}>Reported {relativeTime(w.as_of)}</span> : 'Not reported by the agent yet'}
          </span>
          {fixAllowed ? (
            <Button size="sm" icon={<Wrench />} onClick={() => setFixing(true)}>
              Fix wake settings
            </Button>
          ) : null}
        </div>
      </CardBody>
      {fixing ? <FixWakeDialog d={d} onClose={() => setFixing(false)} /> : null}
    </Card>
  )
}

function WakeHistory({ w }: { w: WakeReadiness }) {
  const rows: [string, React.ReactNode][] = []
  if (w.last_sleep)
    rows.push([
      'Last sleep',
      <span key="s" title={absoluteTime(w.last_sleep.at)}>
        {relativeTime(w.last_sleep.at)} ({sleepKindLabel(w.last_sleep.state)})
      </span>,
    ])
  if (w.last_wake)
    rows.push([
      'Last wake',
      <span key="w" title={absoluteTime(w.last_wake.at)}>
        {relativeTime(w.last_wake.at)}
        {w.last_wake.source ? ` · woken by ${w.last_wake.source}` : ''}
      </span>,
    ])
  return rows.length > 0 ? <KeyValue items={rows} /> : null
}

/** "Fix wake settings" for one PC: what it changes, the short network drop to confirm, and the job it starts. */
export function FixWakeDialog({ d, onClose }: { d: Pick<DeviceDetail, 'id' | 'hostname'>; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const info = usePowerInfo(d.id)
  const wake = info.data?.wake ?? null
  const refusal = info.data?.fix_wake_refusal ?? null
  const offerHibernate = offersHibernateFix(wake)
  const [fastStartup, setFastStartup] = useState(false)
  const users = info.data?.fix_wake_users ?? null
  // "Hibernate after: never" changes the power plan (mains and battery): off unless the admin ticks it.
  const [hibernate, setHibernate] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const [confirmUsers, setConfirmUsers] = useState(false)
  const [job, setJob] = useState<PowerJob | null>(null)
  const [error, setError] = useState<string | null>(null)

  const run = useMutation({
    mutationFn: () =>
      wakeApi.fix(d.id, {
        fast_startup_off: fastStartup,
        hibernate_after_off: offerHibernate && hibernate,
        confirm_network_drop: confirm,
        ...(users ? { confirm_users: confirmUsers } : {}),
      }),
    onSuccess: (j) => {
      setJob(j)
      setError(null)
      toast.success(`Fixing wake settings on ${d.hostname}`)
      void qc.invalidateQueries({ queryKey: ['power-info', d.id] })
      void qc.invalidateQueries({ queryKey: ['jobs'] })
    },
    onError: (e) => setError(e instanceof Error ? e.message : 'Could not start it'),
  })

  const footer = job ? (
    <>
      <ButtonLink to={jobPath(job.id)} variant="secondary">
        Open the job
      </ButtonLink>
      <Button variant="primary" onClick={onClose}>
        Close
      </Button>
    </>
  ) : (
    <>
      <Button onClick={onClose}>Cancel</Button>
      <Button
        variant="primary"
        icon={<Wrench />}
        onClick={() => run.mutate()}
        loading={run.isPending}
        disabled={!fixWakeReady({ confirmDrop: confirm, confirmUsers, users }) || refusal !== null || info.isLoading}
      >
        Fix wake settings
      </Button>
    </>
  )

  return (
    <Dialog open onOpenChange={(v) => !v && onClose()} title={`Fix wake settings on ${d.hostname}?`} footer={footer}>
      <div className="flex flex-col gap-4">
        {job ? (
          <Banner kind="ok" title="Started">
            Orbit is changing the settings now. The job shows what changed; the device page shows the new settings after the
            PC’s next report (within 15 minutes).
          </Banner>
        ) : (
          <>
            <p className="text-base text-muted">{FIX_WAKE_TEXT}</p>
            {info.isLoading ? <Skeleton className="h-10 w-full" /> : null}
            {wake ? (
              <p className="text-sm text-muted">
                Now: <span className="text-text">{wake.reason}.</span> {sendersText(wake)}.
              </p>
            ) : null}
            {refusal ? (
              <Banner kind="crit" title="Orbit refuses this now">
                {refusal}.
              </Banner>
            ) : null}
            <Checkbox
              checked={fastStartup}
              onCheckedChange={setFastStartup}
              label="Also turn off Fast Startup"
              description="Helps wake-on-LAN after a Shut down (it doesn’t affect Sleep). Windows then starts a little slower."
            />
            {offerHibernate ? (
              <Checkbox
                checked={hibernate}
                onCheckedChange={setHibernate}
                label="Also set “Hibernate after” to Never"
                description="A PC that moves from sleep into hibernate often can’t be woken from the network."
              />
            ) : null}
            <Checkbox
              checked={confirm}
              onCheckedChange={setConfirm}
              label="I understand the PC’s network drops for a few seconds"
              description={NETWORK_DROP_TEXT}
            />
            {users ? (
              <Checkbox
                checked={confirmUsers}
                onCheckedChange={setConfirmUsers}
                label={`${users}. I understand`}
                description="The people signed in on this PC or server lose their connection until the card is back."
              />
            ) : null}
            {error ? (
              <p role="alert" className="text-sm text-crit">
                {error}
              </p>
            ) : null}
          </>
        )}
      </div>
    </Dialog>
  )
}
