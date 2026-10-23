// Settings > "PC Helper uninstall" (super admins, request 147): may someone remove PC Helper from a PC without a
// one-time code from IT? Off (the default): Orbit's uninstaller on the PC asks for the code from the PC's page.
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import { uninstallApi, useUninstallSettings } from '@/lib/agent-uninstall'
import { isStepUpCancelled } from '@/lib/step-up'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Field, NativeSelect } from '@/components/ui/form'
import { Skeleton } from '@/components/ui/feedback'
import { useToast } from '@/components/ui/toast'

export function UninstallSettingsCard() {
  const toast = useToast()
  const qc = useQueryClient()
  const q = useUninstallSettings()
  const save = useMutation({
    mutationFn: (open: boolean) => uninstallApi.setOpen(open),
    onSuccess: (saved) => {
      qc.setQueryData(['uninstall-settings'], saved)
      void qc.invalidateQueries({ queryKey: ['device-uninstall'] })
      toast.success(saved.open ? 'PC Helper can now be removed without approval' : 'Removing PC Helper needs a code again')
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not save')
    },
  })
  return (
    <Card>
      <CardHeader
        title="PC Helper uninstall"
        description="Whoever removes PC Helper from a PC always gives a reason, and Orbit raises an alert. Only super admins can change this."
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
            label="Allow PC Helper uninstall without approval"
            help="Off: the uninstaller on the PC asks for a one-time code from the PC's page in Orbit."
            className="max-w-xs"
          >
            {(p) => (
              <NativeSelect
                {...p}
                value={q.data.open ? 'on' : 'off'}
                disabled={save.isPending}
                onChange={(e) => save.mutate(e.target.value === 'on')}
              >
                <option value="off">Off (a code is needed)</option>
                <option value="on">On (no code)</option>
              </NativeSelect>
            )}
          </Field>
        )}
      </CardBody>
    </Card>
  )
}
