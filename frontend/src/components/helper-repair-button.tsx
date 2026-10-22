// "Repair PC Helper" on a Windows PC's page (request 142): Orbit reinstalls PC Helper through remote control, as
// SYSTEM, for a PC whose own updater is broken or missing (POST /devices/{id}/agent/repair-helper; a control job,
// audited; trading PCs only after the market close). Sits next to "Restart Orbit services".
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Wrench } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { canRepairHelper, REPAIR_HELPER_TEXT, repairHelperApi } from '@/lib/helper-repair'
import { jobPath } from '@/lib/power'
import { isStepUpCancelled } from '@/lib/step-up'
import type { DeviceDetail } from '@/lib/types'
import { Button, ButtonLink } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Banner } from '@/components/ui/feedback'
import { useToast } from '@/components/ui/toast'
import { Tooltip } from '@/components/ui/tooltip'

export function HelperRepairButton({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const [open, setOpen] = useState(false)
  if (!canRepairHelper(d, can)) return null
  return (
    <>
      {/* Icon only (the name on hover), so the header's buttons stay on one line. */}
      <Tooltip content="Repair PC Helper">
        <Button icon={<Wrench />} aria-label="Repair PC Helper" onClick={() => setOpen(true)} />
      </Tooltip>
      {open ? <HelperRepairDialog d={d} onClose={() => setOpen(false)} /> : null}
    </>
  )
}

export function HelperRepairDialog({ d, onClose }: { d: Pick<DeviceDetail, 'id' | 'hostname'>; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [jobId, setJobId] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const run = useMutation({
    mutationFn: () => repairHelperApi.start(d.id),
    onSuccess: (j) => {
      setJobId(j.id)
      setError(null)
      toast.success(`Repairing PC Helper on ${d.hostname}`)
      void qc.invalidateQueries({ queryKey: ['jobs'] })
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(e instanceof Error ? e.message : 'Could not start the repair')
    },
  })
  const footer =
    jobId !== null ? (
      <>
        <ButtonLink to={jobPath(jobId)} variant="secondary">
          Open the job
        </ButtonLink>
        <Button variant="primary" onClick={onClose}>
          Close
        </Button>
      </>
    ) : (
      <>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" icon={<Wrench />} onClick={() => run.mutate()} loading={run.isPending}>
          Repair PC Helper
        </Button>
      </>
    )
  return (
    <Dialog open onOpenChange={(v) => !v && onClose()} title={`Repair PC Helper on ${d.hostname}?`} footer={footer}>
      <div className="flex flex-col gap-3">
        {jobId !== null ? (
          <Banner kind="ok" title="Started">
            The job shows the result in a few minutes. The device page shows the new PC Helper version after the PC’s next
            report.
          </Banner>
        ) : (
          <p className="text-base text-muted">{REPAIR_HELPER_TEXT}</p>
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
