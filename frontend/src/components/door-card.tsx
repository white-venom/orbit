// Device page: the "Outside door" card (request 71). The PC's door certificates, when it last came in through the door
// and from where, and Revoke (cut it off at once: a lost or stolen laptop, someone leaving) / Allow again (super admins).
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Ban, DoorOpen, RotateCcw } from 'lucide-react'
import type { DeviceDetail } from '@/lib/types'
import { AGENT_DEVICE_TYPES } from '@/lib/status'
import { certStateLabel, deviceDoorLabel, deviceDoorText, doorApi, useDeviceDoor } from '@/lib/door'
import { absoluteDate, absoluteTime, relativeTime } from '@/lib/format'
import { isStepUpCancelled } from '@/lib/step-up'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Field, Input } from '@/components/ui/form'
import { KeyValue, Skeleton } from '@/components/ui/feedback'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'
import { Mono } from '@/components/domain'

function RevokeDialog({ d, onClose }: { d: Pick<DeviceDetail, 'id' | 'hostname'>; onClose: () => void }) {
  const toast = useToast()
  const qc = useQueryClient()
  const [reason, setReason] = useState('')
  const m = useMutation({
    mutationFn: () => doorApi.revoke(d.id, reason.trim()),
    onSuccess: (r) => {
      qc.setQueryData(['device-door', d.id], r)
      void qc.invalidateQueries({ queryKey: ['door-status'] })
      toast.success(`${d.hostname} can no longer use the outside door`)
      onClose()
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not revoke'),
  })
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Revoke ${d.hostname}'s outside door access?`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger-solid" loading={m.isPending} onClick={() => m.mutate()}>
            Revoke now
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-3">
        <p className="text-base text-muted">
          Its connections through the door end at once and Orbit signs no new certificate for it until a super admin
          allows it again. In the office it keeps working as before. If it tries the door again, Alerts shows it (with
          the address it came from).
        </p>
        <Field label="Reason (shown on the card and in the audit log)">
          {(p) => (
            <Input {...p} value={reason} maxLength={200} placeholder="e.g. Laptop lost" onChange={(e) => setReason(e.target.value)} />
          )}
        </Field>
      </div>
    </Dialog>
  )
}

/** The "Outside door" card in the device page Overview (agent devices only). */
export function DoorCard({ d }: { d: DeviceDetail }) {
  const capable = AGENT_DEVICE_TYPES.includes(d.type) && d.discovered_by === 'agent'
  const q = useDeviceDoor(d.id, capable)
  const toast = useToast()
  const qc = useQueryClient()
  const [revoking, setRevoking] = useState(false)
  const allow = useMutation({
    mutationFn: () => doorApi.allow(d.id),
    onSuccess: (r) => {
      qc.setQueryData(['device-door', d.id], r)
      toast.success(`${d.hostname} may use the outside door again`)
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not allow it again')
    },
  })
  if (!capable) return null
  // Switched off (the default since 23 Oct 2026, Settings > Outside door): no card, not even while it loads.
  if (q.data ? !q.data.enabled : !q.isError) return null
  const door = q.data
  const current = door?.certificates.find((c) => c.state === 'active') ?? null
  return (
    <Card>
      <CardHeader
        title={
          <span className="flex items-center gap-2">
            <DoorOpen className="size-4 text-muted" aria-hidden />
            Outside door
          </span>
        }
        actions={door ? <StatusBadge status={deviceDoorLabel[door.state]} /> : undefined}
      />
      <CardBody className="flex flex-col gap-3">
        {q.isLoading || !door ? (
          q.isError ? (
            <p className="text-sm text-subtle">The outside door's details can't be loaded now.</p>
          ) : (
            <Skeleton className="h-12 w-full" />
          )
        ) : (
          <>
            <p className="text-sm text-muted">{deviceDoorText(door, d.hostname)}</p>
            <KeyValue
              items={[
                ...(door.blocked
                  ? [
                      [
                        'Revoked',
                        <span key="r">
                          <span title={door.blocked_at ? absoluteTime(door.blocked_at) : undefined}>
                            {door.blocked_at ? relativeTime(door.blocked_at) : ''}
                          </span>
                          {door.blocked_by ? ` by ${door.blocked_by}` : ''}
                          {door.blocked_reason ? <span className="block text-xs text-muted">{door.blocked_reason}</span> : null}
                        </span>,
                      ] as [string, React.ReactNode],
                    ]
                  : []),
                ...(door.last_used_at
                  ? [
                      [
                        'Last through the door',
                        <span key="u">
                          <span title={absoluteTime(door.last_used_at)}>{relativeTime(door.last_used_at)}</span>
                          {door.last_ip ? (
                            <>
                              {' '}
                              from <Mono>{door.last_ip}</Mono>
                            </>
                          ) : null}
                          {door.tunnels_open > 0 ? <span className="text-subtle"> · connected now</span> : null}
                        </span>,
                      ] as [string, React.ReactNode],
                    ]
                  : []),
                ...(current
                  ? [
                      [
                        'Certificate',
                        <span key="c">
                          until {absoluteDate(current.not_after)}
                          <span className="block text-xs text-subtle">
                            {current.key_type} · serial <span className="font-mono">{current.serial.slice(0, 16)}</span>
                          </span>
                        </span>,
                      ] as [string, React.ReactNode],
                    ]
                  : []),
              ]}
            />
            {door.certificates.length > (current ? 1 : 0) ? (
              <details className="text-sm">
                <summary className="cursor-pointer text-link">Earlier certificates ({door.certificates.length - (current ? 1 : 0)})</summary>
                <ul className="mt-2 divide-y divide-border">
                  {door.certificates
                    .filter((c) => c !== current)
                    .map((c) => (
                      <li key={c.id} className="flex flex-wrap items-center justify-between gap-2 py-1.5">
                        <span className="text-xs text-muted">
                          {absoluteDate(c.issued_at)} – {absoluteDate(c.not_after)}
                          {c.revoked_reason ? ` · ${c.revoked_reason}` : ''}
                        </span>
                        <StatusBadge status={certStateLabel[c.state]} />
                      </li>
                    ))}
                </ul>
              </details>
            ) : null}
            {(door.can_revoke && !door.blocked) || (door.can_allow && door.blocked) ? (
              <div className="flex flex-wrap gap-2 border-t border-border pt-3">
                {door.can_revoke && !door.blocked ? (
                  <Button size="sm" variant="danger" icon={<Ban />} onClick={() => setRevoking(true)}>
                    Revoke
                  </Button>
                ) : null}
                {door.can_allow && door.blocked ? (
                  <Button size="sm" icon={<RotateCcw />} loading={allow.isPending} onClick={() => allow.mutate()}>
                    Allow again
                  </Button>
                ) : null}
              </div>
            ) : null}
          </>
        )}
      </CardBody>
      {revoking ? <RevokeDialog d={d} onClose={() => setRevoking(false)} /> : null}
    </Card>
  )
}
