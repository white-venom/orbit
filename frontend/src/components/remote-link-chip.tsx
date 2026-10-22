// The device page's "Remote control: ..." chip (T7): shown only when remote control should work on this device but
// doesn't. A click opens why (the backend's plain reason and fix), whether an antivirus is the cause, what the PC's own
// agent reports, and "Repair remote control" (devices.manage + remote.control): the PC's updater reinstalls its
// MeshCentral agent from Orbit's signed agent release at its next check-in (a Trading PC after the market closes).
// When Orbit can't tell whose MeshCentral agent is on the PC (no readable .msh), only "Replace anyway" is offered, with a
// warning that another remote tool's agent would be replaced.
import { useState } from 'react'
import * as P from '@radix-ui/react-popover'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Wrench, X } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { antivirusText, remoteLinkApi, remoteLinkChip, repairOpen, repairText, reportRows } from '@/lib/remote-link'
import type { DeviceDetail, RemoteLink } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'

const panel =
  'z-50 flex max-h-[var(--radix-popover-content-available-height)] w-96 max-w-[calc(100vw-32px)] flex-col overflow-y-auto rounded-md border border-border bg-surface text-sm text-text shadow-pop'

type Ask = 'repair' | 'replace' | null

export function RemoteLinkChip({ d, className }: { d: DeviceDetail; className?: string }) {
  const { can } = useAuth()
  const toast = useToast()
  const qc = useQueryClient()
  const [ask, setAsk] = useState<Ask>(null)
  const link = d.remote_link
  const repair = useMutation({
    mutationFn: (replaceUnknown: boolean) => remoteLinkApi.repair(d.id, replaceUnknown),
    onSuccess: (next: RemoteLink) => {
      setAsk(null)
      const close = next.repair?.waits_for_close
      toast.success(
        close
          ? `Repair asked: this is a Trading PC, so it runs after the market closes (${close})`
          : 'Repair asked: the PC reinstalls its MeshCentral agent within about 15 minutes',
      )
      void qc.invalidateQueries({ queryKey: ['device', d.id] })
    },
    onError: (e) => {
      setAsk(null)
      toast.error(e instanceof Error ? e.message : 'Could not ask for the repair')
      void qc.invalidateQueries({ queryKey: ['device', d.id] })
    },
  })
  const chip = remoteLinkChip(link)
  if (!link || !chip) return null
  const rows = reportRows(link.report)
  const status = repairText(link.repair)
  const mayRepair = can('devices.manage') && can('remote.control') && !d.view_only
  const waiting = repairOpen(link.repair)
  const noun = d.type === 'server' || d.type === 'rdp_server' ? 'server' : 'PC'

  return (
    <>
      <P.Root>
        <P.Trigger asChild>
          <button
            type="button"
            className={cn('inline-flex rounded-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring', className)}
            aria-label={`${chip.label}. Show why`}
          >
            <StatusBadge status={chip} />
          </button>
        </P.Trigger>
        <P.Portal>
          <P.Content side="bottom" align="start" sideOffset={6} collisionPadding={16} aria-label="Remote control" className={panel}>
            <div className="flex items-center justify-between gap-2 border-b border-border py-1.5 pl-3 pr-1.5">
              <p className="min-w-0 truncate text-sm font-medium">{link.checking ? 'Checking remote control' : "Why remote control doesn't work"}</p>
              <P.Close
                aria-label="Close"
                className="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted transition-colors duration-[120ms] hover:bg-surface-2 hover:text-text [&_svg]:size-4"
              >
                <X aria-hidden />
              </P.Close>
            </div>
            <div className="flex flex-col gap-3 p-3">
              {link.reason ? <p>{link.reason}</p> : null}
              {link.fix ? (
                <div>
                  <p className="text-xs font-medium text-muted">What to do</p>
                  <p>{link.fix}</p>
                </div>
              ) : null}
              <div>
                <p className="text-xs font-medium text-muted">Is an antivirus the cause?</p>
                <p>{antivirusText(link)}</p>
              </div>
              {rows.length > 0 ? (
                <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
                  {rows.map(([k, v]) => (
                    <div key={k} className="contents">
                      <dt className="text-muted">{k}</dt>
                      <dd className="min-w-0 break-words">{v}</dd>
                    </div>
                  ))}
                </dl>
              ) : null}
              {status ? <p className="rounded-sm bg-surface-2 p-2 text-xs">{status}</p> : null}
              {mayRepair && link.can_repair ? (
                <div>
                  <Button icon={<Wrench />} disabled={waiting} loading={repair.isPending} onClick={() => setAsk('repair')}>
                    Repair remote control
                  </Button>
                </div>
              ) : mayRepair && link.repair_blocker ? (
                <div className="flex flex-col gap-2">
                  <p className="text-xs text-muted">{link.repair_blocker}</p>
                  {link.can_replace_unknown ? (
                    <div>
                      <Button
                        variant="danger"
                        icon={<AlertTriangle />}
                        disabled={waiting}
                        loading={repair.isPending}
                        onClick={() => setAsk('replace')}
                      >
                        Replace anyway
                      </Button>
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          </P.Content>
        </P.Portal>
      </P.Root>
      <Dialog
        open={ask !== null}
        onOpenChange={(open) => (open ? null : setAsk(null))}
        title={ask === 'replace' ? `Replace the MeshCentral agent on ${d.hostname}?` : `Repair remote control on ${d.hostname}?`}
        footer={
          <>
            <Button onClick={() => setAsk(null)}>Cancel</Button>
            <Button
              variant={ask === 'replace' ? 'danger-solid' : 'primary'}
              loading={repair.isPending}
              onClick={() => repair.mutate(ask === 'replace')}
            >
              {ask === 'replace' ? 'Replace anyway' : 'Repair'}
            </Button>
          </>
        }
      >
        <div className="flex flex-col gap-2 text-base text-muted">
          {ask === 'replace' ? (
            <p>
              Orbit can't tell whose MeshCentral agent is on this {noun}. If another remote tool (another company's support
              software, for example) uses it, that tool stops working: its agent is replaced by Orbit's. Do this only if you
              know no other remote tool uses MeshCentral on this {noun}.
            </p>
          ) : null}
          <p>
            At its next check-in (within about 15 minutes; a Trading PC after the market closes) the {noun} reinstalls its
            MeshCentral agent from Orbit's signed agent release. Nobody at the {noun} has to do anything.
          </p>
        </div>
      </Dialog>
    </>
  )
}
