// The device page's "Remote control: ..." chip (T7): shown only when remote control should work on this device but
// doesn't. A click opens why (the backend's plain reason and fix), whether an antivirus is the cause, what the PC's own
// agent reports, and "Repair remote control" (devices.manage + remote.control): the PC's updater reinstalls its
// MeshCentral agent from Orbit's signed installer at its next check-in.
import { useState } from 'react'
import * as P from '@radix-ui/react-popover'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Wrench, X } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { ANTIVIRUS_TEXT, remoteLinkApi, remoteLinkChip, repairOpen, repairText, reportRows } from '@/lib/remote-link'
import type { DeviceDetail } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'

const panel =
  'z-50 flex max-h-[var(--radix-popover-content-available-height)] w-96 max-w-[calc(100vw-32px)] flex-col overflow-y-auto rounded-md border border-border bg-surface text-sm text-text shadow-pop'

export function RemoteLinkChip({ d, className }: { d: DeviceDetail; className?: string }) {
  const { can } = useAuth()
  const toast = useToast()
  const qc = useQueryClient()
  const [confirm, setConfirm] = useState(false)
  const link = d.remote_link
  const repair = useMutation({
    mutationFn: () => remoteLinkApi.repair(d.id),
    onSuccess: () => {
      setConfirm(false)
      toast.success('Repair asked: the PC reinstalls its MeshCentral agent within about 15 minutes')
      void qc.invalidateQueries({ queryKey: ['device', d.id] })
    },
    onError: (e) => {
      setConfirm(false)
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
              <p className="min-w-0 truncate text-sm font-medium">Why remote control doesn't work</p>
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
                <p>{ANTIVIRUS_TEXT[link.antivirus]}</p>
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
                  <Button icon={<Wrench />} disabled={waiting} loading={repair.isPending} onClick={() => setConfirm(true)}>
                    Repair remote control
                  </Button>
                </div>
              ) : mayRepair && link.repair_blocker ? (
                <p className="text-xs text-muted">{link.repair_blocker}</p>
              ) : null}
            </div>
          </P.Content>
        </P.Portal>
      </P.Root>
      <Dialog
        open={confirm}
        onOpenChange={setConfirm}
        title={`Repair remote control on ${d.hostname}?`}
        footer={
          <>
            <Button onClick={() => setConfirm(false)}>Cancel</Button>
            <Button variant="primary" loading={repair.isPending} onClick={() => repair.mutate()}>
              Repair
            </Button>
          </>
        }
      >
        <p className="text-base text-muted">
          At its next check-in (within about 15 minutes) the {noun} reinstalls its MeshCentral agent from Orbit's signed agent
          installer. Nobody at the {noun} has to do anything.
        </p>
      </Dialog>
    </>
  )
}
