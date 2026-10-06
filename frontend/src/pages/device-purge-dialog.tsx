import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { api } from '@/lib/api'
import { isStepUpCancelled } from '@/lib/step-up'
import { purgeConfirmed, purgedRowCount } from '@/lib/device-purge'
import { Dialog } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Field, Input } from '@/components/ui/form'
import { useToast } from '@/components/ui/toast'

/** "Delete for good…" on a retired device: type the hostname; the device and all its history are removed. */
export function PurgeDeviceDialog({ device, onClose }: { device: { id: number; hostname: string }; onClose: () => void }) {
  const [typed, setTyped] = useState('')
  const navigate = useNavigate()
  const qc = useQueryClient()
  const toast = useToast()
  const purge = useMutation({
    mutationFn: () => api.purgeDevice(device.id, typed.trim()),
    onSuccess: (r) => {
      toast.success(`${device.hostname} deleted for good (${purgedRowCount(r)} related rows). ${r.zabbix_note}`)
      for (const key of ['devices', 'tree', 'overview', 'security', 'events']) void qc.invalidateQueries({ queryKey: [key] })
      qc.removeQueries({ queryKey: ['device', device.id] })
      onClose()
      navigate('/devices')
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not delete the device')
    },
  })
  const ok = purgeConfirmed(typed, device.hostname)

  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Delete ${device.hostname} for good?`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger-solid" disabled={!ok} loading={purge.isPending} onClick={() => purge.mutate()}>
            Delete for good
          </Button>
        </>
      }
    >
      <div className="space-y-3 text-base text-muted">
        <p>
          This removes the device and everything tied to it: jobs, screenshots, events, logins, RDP sessions, usage data and
          settings. It cannot be undone. The audit log keeps one line about it.
        </p>
        <p>The matching Zabbix host is not touched. Remove it in Zabbix if it is still there.</p>
        <Field label={`Type ${device.hostname} to confirm`}>
          {(p) => <Input {...p} value={typed} autoComplete="off" onChange={(e) => setTyped(e.target.value)} />}
        </Field>
      </div>
    </Dialog>
  )
}
