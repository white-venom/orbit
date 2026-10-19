// "Restart Orbit services" on a Windows PC's page (request 116): stops a hung WMI helper, restarts Orbit Monitor, and
// restarts Orbit Remote 15 seconds later (POST /devices/{id}/agent/restart-services, through MeshCentral, audited).
import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { RefreshCcw } from 'lucide-react'
import { apiPost } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { isLinux } from '@/lib/status'
import type { DeviceDetail } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/dialog'
import { useToast } from '@/components/ui/toast'

export function OrbitServicesButton({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const toast = useToast()
  const [open, setOpen] = useState(false)
  const m = useMutation({
    mutationFn: () => apiPost<{ ok: boolean; message: string }>(`/devices/${d.id}/agent/restart-services`),
    onSuccess: (r) => {
      setOpen(false)
      if (r.ok) toast.success(`${d.hostname}: ${r.message}`)
      else toast.error(`${d.hostname}: ${r.message}`)
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not restart the Orbit services'),
  })
  if (isLinux(d) || !can('devices.manage') || !can('remote.control')) return null
  return (
    <>
      <Button icon={<RefreshCcw />} onClick={() => setOpen(true)}>
        Restart Orbit services
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={`Restart Orbit services on ${d.hostname}?`}
        body="Use it when the PC shows stale data or remote control is stuck. Orbit stops the WMI helper (Windows starts it again by itself), restarts Orbit Monitor, and restarts Orbit Remote 15 seconds later: an open remote session drops for about half a minute. The person at the PC is not interrupted otherwise."
        confirmLabel="Restart services"
        loading={m.isPending}
        onConfirm={() => m.mutate()}
      />
    </>
  )
}
