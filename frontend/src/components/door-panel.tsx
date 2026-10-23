// Firewalls page: the "Outside door" panel (request 71). Whether the door is open, what it let through, what it
// refused and which addresses it blocks for a while, with Unblock (firewall.control) and the never-block list (super
// admins). docs/setup/outside-door-safety.md is the sheet for the firewall team.
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { DoorOpen, Save, Unlock } from 'lucide-react'
import {
  addressError,
  blockRuleText,
  doorApi,
  doorView,
  parseAddressList,
  useDoorStatus,
  type DoorBlock,
  type DoorStatus,
} from '@/lib/door'
import { absoluteTime, formatNumber, relativeTime } from '@/lib/format'
import { isStepUpCancelled } from '@/lib/step-up'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/dialog'
import { ErrorState, KeyValue, Skeleton } from '@/components/ui/feedback'
import { Field } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'
import { Mono } from '@/components/domain'

function When({ ts }: { ts: string | null }) {
  if (!ts) return <span className="text-subtle">never</span>
  return <span title={absoluteTime(ts)}>{relativeTime(ts)}</span>
}

function BlockedList({ s, onUnblock }: { s: DoorStatus; onUnblock: (b: DoorBlock) => void }) {
  if (s.blocked.length === 0) return <p className="text-sm text-subtle">No address is blocked now.</p>
  return (
    <ul className="divide-y divide-border">
      {s.blocked.map((b) => (
        <li key={b.ip} className="flex flex-col gap-1 py-2 first:pt-0 last:pb-0 sm:flex-row sm:items-center sm:justify-between">
          <span className="min-w-0">
            <Mono>{b.ip}</Mono>
            <span className="ml-2 text-xs text-muted">
              until <span title={absoluteTime(b.until)}>{absoluteTime(b.until)}</span>
              {b.times > 1 ? ` · blocked ${b.times} times` : ''}
            </span>
            <span className="block break-words text-xs text-muted">{b.reason}</span>
          </span>
          {s.can_unblock ? (
            <Button size="sm" icon={<Unlock />} onClick={() => onUnblock(b)} aria-label={`Unblock ${b.ip}`}>
              Unblock
            </Button>
          ) : null}
        </li>
      ))}
    </ul>
  )
}

function NeverBlockEditor({ s }: { s: DoorStatus }) {
  const toast = useToast()
  const qc = useQueryClient()
  const [text, setText] = useState(s.never_block.join('\n'))
  const list = parseAddressList(text)
  const error = list.map(addressError).find((e) => e) ?? null
  const changed = list.join(',') !== s.never_block.join(',')
  const save = useMutation({
    mutationFn: () => doorApi.setNeverBlock(list),
    onSuccess: (r) => {
      setText(r.addresses.join('\n'))
      void qc.invalidateQueries({ queryKey: ['door-status'] })
      toast.success('Never-block list saved')
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not save')
    },
  })
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(e) => {
        e.preventDefault()
        if (!error && changed) save.mutate()
      }}
    >
      <Field
        label="Never block these addresses"
        error={error}
        help="The branches' fixed public IPs (one per line, or a range like 203.0.113.0/28). Their refused attempts are still counted."
      >
        {(p) => (
          <textarea
            {...p}
            rows={3}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="203.0.113.10"
            className="min-h-20 w-full resize-y rounded-md border border-border-strong bg-surface px-2.5 py-2 font-mono text-sm text-text placeholder:text-subtle transition-colors duration-[120ms] hover:border-muted focus-visible:border-ring dark:bg-surface-2 aria-[invalid=true]:border-crit-dot"
          />
        )}
      </Field>
      <div>
        <Button type="submit" size="sm" icon={<Save />} disabled={!changed || !!error} loading={save.isPending}>
          Save list
        </Button>
      </div>
    </form>
  )
}

function UnblockDialog({ b, onClose }: { b: DoorBlock; onClose: () => void }) {
  const toast = useToast()
  const qc = useQueryClient()
  const m = useMutation({
    mutationFn: () => doorApi.unblock(b.ip),
    onSuccess: () => {
      toast.success(`${b.ip} unblocked`)
      void qc.invalidateQueries({ queryKey: ['door-status'] })
      onClose()
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not unblock')
    },
  })
  return (
    <ConfirmDialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Unblock ${b.ip}?`}
      confirmLabel="Unblock"
      loading={m.isPending}
      onConfirm={() => m.mutate()}
      body={
        <>
          The door lets {b.ip} try again now instead of {absoluteTime(b.until)}. Do this when it is a branch or a PC you
          know (then also add it to the never-block list). An address that keeps failing is blocked again, for longer.
        </>
      }
    />
  )
}

/** The "Outside door" panel on the Firewalls page. */
export function DoorPanel() {
  const q = useDoorStatus()
  const [unblocking, setUnblocking] = useState<DoorBlock | null>(null)
  const s = q.data
  const view = s ? doorView(s) : null
  // Switched off (the default since 23 Oct 2026, Settings > Outside door): no panel, not even while it loads.
  if (s ? !s.enabled : !q.isError) return null
  return (
    <section className="mt-6" aria-label="Outside door">
      <Card>
        <CardHeader
          title={
            <span className="flex items-center gap-2">
              <DoorOpen className="size-4 text-muted" aria-hidden />
              Outside door: PCs on other networks
            </span>
          }
          description="One port the office firewall forwards to this server; each PC needs its own Orbit certificate."
          actions={view ? <StatusBadge status={view} /> : undefined}
        />
        <CardBody className="flex flex-col gap-4">
          {q.isError && !s ? (
            <ErrorState error={q.error} onRetry={() => void q.refetch()} />
          ) : !s || !view ? (
            <Skeleton className="h-40 w-full" />
          ) : (
            <>
              <p className="text-sm text-muted">{view.text}</p>
              <KeyValue
                items={[
                  [
                    'Door guard',
                    s.guard ? (
                      <span>
                        {s.guard.running ? 'Running' : 'Not running'} · last report <When ts={s.guard.seen_at} />
                        {s.guard.version ? <span className="text-subtle"> · {s.guard.version}</span> : null}
                      </span>
                    ) : (
                      <span className="text-subtle">Never reported</span>
                    ),
                  ],
                  [
                    'PCs with a certificate',
                    <span key="c">
                      {formatNumber(s.certificates.pcs)}
                      <span className="text-subtle">
                        {' '}
                        · used in the last 7 days {formatNumber(s.certificates.used_7d)}
                        {s.certificates.revoked ? ` · revoked ${formatNumber(s.certificates.revoked)}` : ''}
                      </span>
                    </span>,
                  ],
                  ['Connected now', `${formatNumber(s.pcs_connected)} ${s.pcs_connected === 1 ? 'PC' : 'PCs'}, ${formatNumber(s.tunnels_open)} ${s.tunnels_open === 1 ? 'connection' : 'connections'}`],
                  [
                    'Refused (24h)',
                    s.refused_24h > 0
                      ? `${formatNumber(s.refused_24h)} ${s.refused_24h === 1 ? 'attempt' : 'attempts'} from ${formatNumber(s.addresses_24h)} ${s.addresses_24h === 1 ? 'address' : 'addresses'}`
                      : 'None',
                  ],
                  ['Blocked now', s.blocked.length > 0 ? `${s.blocked.length} ${s.blocked.length === 1 ? 'address' : 'addresses'}` : 'None'],
                ]}
              />
              <p className="text-xs text-muted">{blockRuleText(s.rules)} Each PC's certificate lasts {s.rules.cert_days} days and is renewed by the PC itself.</p>
              <div>
                <h3 className="mb-1.5 text-xs font-medium uppercase tracking-[0.04em] text-muted">Blocked addresses</h3>
                <BlockedList s={s} onUnblock={setUnblocking} />
              </div>
              {s.top_refused.length > 0 ? (
                <div>
                  <h3 className="mb-1.5 text-xs font-medium uppercase tracking-[0.04em] text-muted">Most refused (24h)</h3>
                  <ul className="divide-y divide-border">
                    {s.top_refused.map((r) => (
                      <li key={r.ip} className="flex flex-col gap-0.5 py-1.5 first:pt-0 last:pb-0 sm:flex-row sm:items-baseline sm:justify-between">
                        <span>
                          <Mono>{r.ip}</Mono>
                          <span className="ml-2 text-xs text-muted">{r.reasons.map((x) => `${x.label} (${formatNumber(x.count)})`).join(' · ')}</span>
                        </span>
                        <span className="text-sm">
                          {formatNumber(r.count)} <span className="text-xs text-subtle">· last <When ts={r.last_at} /></span>
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
              {s.can_edit_never_block ? (
                <NeverBlockEditor key={s.never_block.join(',')} s={s} />
              ) : s.never_block.length > 0 ? (
                <p className="text-sm text-muted">
                  Never blocked: <span className="font-mono text-[12.5px]">{s.never_block.join(', ')}</span>
                </p>
              ) : null}
            </>
          )}
        </CardBody>
      </Card>
      {unblocking ? <UnblockDialog b={unblocking} onClose={() => setUnblocking(null)} /> : null}
    </section>
  )
}
