// Settings → "Outside door" (super admins): the on / off switch for the outside door (request 71). Off since 23 Oct 2026:
// the firewall team refused the port-forward and the office networks reach Orbit by LAN cable (request 137). Off hides
// the Firewalls panel and the device card and makes the server refuse door certificates and tunnels.
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import { doorApi, useDoorSettings } from '@/lib/door'
import { isStepUpCancelled } from '@/lib/step-up'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Field, NativeSelect } from '@/components/ui/form'
import { Skeleton } from '@/components/ui/feedback'
import { useToast } from '@/components/ui/toast'

export function OutsideDoorCard() {
  const toast = useToast()
  const qc = useQueryClient()
  const q = useDoorSettings()
  const save = useMutation({
    mutationFn: (on: boolean) => doorApi.setEnabled(on),
    onSuccess: (saved) => {
      qc.setQueryData(['door-settings'], saved)
      void qc.invalidateQueries({ queryKey: ['door-status'] })
      void qc.invalidateQueries({ queryKey: ['device-door'] })
      toast.success(saved.enabled ? 'Outside door switched on' : 'Outside door switched off')
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not save')
    },
  })
  return (
    <Card>
      <CardHeader
        title="Outside door"
        description="Lets PCs on other networks reach Orbit through one port on the office firewall. Only super admins can change it."
      />
      <CardBody>
        {q.isLoading ? (
          <Skeleton className="h-12 w-full" />
        ) : q.isError || !q.data ? (
          <div className="flex flex-wrap items-center gap-2">
            <p role="alert" className="text-sm text-crit">
              Could not load the setting: {q.error instanceof Error ? q.error.message : 'unknown error'}
            </p>
            <Button size="sm" icon={<RefreshCw />} onClick={() => void q.refetch()}>
              Retry
            </Button>
          </div>
        ) : (
          <Field
            label="Outside door for PCs on other networks"
            help="Needs the office firewall to forward a port to this server (docs/setup/outside-networks.md)."
            className="max-w-xs"
          >
            {(p) => (
              <NativeSelect
                {...p}
                value={q.data.enabled ? 'on' : 'off'}
                disabled={save.isPending}
                onChange={(e) => save.mutate(e.target.value === 'on')}
              >
                <option value="off">Off</option>
                <option value="on">On</option>
              </NativeSelect>
            )}
          </Field>
        )}
      </CardBody>
    </Card>
  )
}
