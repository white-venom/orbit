// The device page's "PC Helper uninstall" card (request 147): "PC Helper removed (by <user>, <reason>, <time>)" once
// Orbit's uninstaller reported it, and the one-time uninstall code (devices.manage, "Confirm it's you"; shown once,
// valid 24 hours, one use). Agent devices only.
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { KeyRound } from 'lucide-react'
import type { DeviceDetail } from '@/lib/types'
import { uninstallApi, useDeviceUninstall, type UninstallCode } from '@/lib/agent-uninstall'
import { useAuth } from '@/lib/auth'
import { absoluteTime, relativeTime } from '@/lib/format'
import { isStepUpCancelled } from '@/lib/step-up'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { useToast } from '@/components/ui/toast'

export function DeviceUninstallCard({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const toast = useToast()
  const qc = useQueryClient()
  const agent = d.discovered_by === 'agent'
  const q = useDeviceUninstall(d.id, agent)
  const [made, setMade] = useState<UninstallCode | null>(null)
  const make = useMutation({
    mutationFn: () => uninstallApi.makeCode(d.id),
    onSuccess: (c) => {
      setMade(c)
      void qc.invalidateQueries({ queryKey: ['device-uninstall', d.id] })
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not make a code')
    },
  })
  if (!agent || !q.data) return null
  const u = q.data
  const manage = can('devices.manage')
  if (!u.removed && !manage) return null
  return (
    <Card>
      <CardHeader
        title="PC Helper uninstall"
        description={
          u.open
            ? 'Anyone with admin rights on the PC can remove PC Helper (Settings allows it without approval). A reason is always asked for.'
            : 'Removing PC Helper on the PC needs a one-time code from here. A reason is always asked for.'
        }
      />
      <CardBody className="flex flex-col gap-3 text-sm">
        {u.removed ? (
          <p role="status" className="break-words text-crit">
            PC Helper removed (by <span className="font-medium">{u.removed.by}</span>, {u.removed.reason},{' '}
            <span title={absoluteTime(u.removed.at)}>{relativeTime(u.removed.at)}</span>)
          </p>
        ) : null}
        {manage && !u.open ? (
          <div className="flex flex-col gap-2">
            {made ? (
              <div className="rounded-md border border-border p-3">
                <p className="text-muted">One-time uninstall code (shown only now; works once, for 24 hours):</p>
                <p className="mt-1 font-mono text-lg tracking-wider text-text" aria-label="Uninstall code">
                  {made.code}
                </p>
              </div>
            ) : u.code ? (
              <p className="text-muted">
                A code ending in <span className="font-mono">…{u.code.hint}</span> made by {u.code.by} works until{' '}
                {absoluteTime(u.code.expires_at)}.
              </p>
            ) : null}
            <div>
              <Button size="sm" icon={<KeyRound />} disabled={make.isPending} onClick={() => make.mutate()}>
                {u.code || made ? 'New uninstall code' : 'Uninstall code'}
              </Button>
            </div>
          </div>
        ) : null}
      </CardBody>
    </Card>
  )
}
