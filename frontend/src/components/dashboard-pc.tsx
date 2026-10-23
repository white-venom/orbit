// "Dashboard PC" on a Windows PC's page (request 152): a small chip next to the remote-control chip while it is on (or
// turning off), and an icon button among the header controls (devices.manage + remote.control). Both open one dialog
// that says what it does and turns the setting on or off ("Confirm it's you" comes from lib/api.ts). The same setting
// as Admin > Dashboard PCs and the staff dialog's "Their PC(s)".
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { MonitorCheck } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import {
  canSetDashboardPc,
  DASHBOARD_PC_TEXT,
  dashboardPcApi,
  dashboardPcStatus,
  showsDashboardPc,
  type DashboardPc,
} from '@/lib/dashboard-pcs'
import { isStepUpCancelled } from '@/lib/step-up'
import type { DeviceDetail } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'
import { Tooltip } from '@/components/ui/tooltip'

const key = (id: number) => ['dashboard-pc', id]

function useDashboardPc(d: DeviceDetail) {
  return useQuery({
    queryKey: key(d.id),
    queryFn: () => dashboardPcApi.get(d.id),
    enabled: showsDashboardPc(d),
    // While Orbit still waits for the PC, look again now and then.
    refetchInterval: (q) => (q.state.data?.state === 'waiting' ? 30_000 : false),
  })
}

export function DashboardPcChip({ d }: { d: DeviceDetail }) {
  const q = useDashboardPc(d)
  const [open, setOpen] = useState(false)
  const p = q.data
  if (!showsDashboardPc(d) || !p || (!p.on && p.state === 'off')) return null
  const st = dashboardPcStatus(p)
  return (
    <>
      <button
        type="button"
        className="inline-flex rounded-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring"
        aria-label={`Dashboard PC: ${st.label}. Show details`}
        onClick={() => setOpen(true)}
      >
        <StatusBadge status={{ kind: st.kind, label: `Dashboard PC: ${st.label}` }} />
      </button>
      {open ? <DashboardPcDialog d={d} p={p} onClose={() => setOpen(false)} /> : null}
    </>
  )
}

export function DashboardPcButton({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const q = useDashboardPc(d)
  const [open, setOpen] = useState(false)
  if (!canSetDashboardPc(d, can)) return null
  return (
    <>
      {/* Icon only (the name on hover), so the header's buttons stay on one line. */}
      <Tooltip content="Dashboard PC">
        <Button icon={<MonitorCheck />} aria-label="Dashboard PC" onClick={() => setOpen(true)} />
      </Tooltip>
      {open ? <DashboardPcDialog d={d} p={q.data} onClose={() => setOpen(false)} /> : null}
    </>
  )
}

function DashboardPcDialog({ d, p, onClose }: { d: DeviceDetail; p: DashboardPc | undefined; onClose: () => void }) {
  const { can } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const [error, setError] = useState<string | null>(null)
  const on = p?.on ?? false
  const set = useMutation({
    mutationFn: (v: boolean) => dashboardPcApi.set(d.id, v),
    onSuccess: (next) => {
      qc.setQueryData(key(d.id), next)
      void qc.invalidateQueries({ queryKey: ['dashboard-pcs'] })
      const st = dashboardPcStatus(next)
      if (next.state === 'failed') toast.error(`${d.hostname}: ${next.detail ?? 'Failed'}`)
      else toast.success(`${d.hostname}: Dashboard PC ${next.on ? 'on' : 'off'} (${st.label.toLowerCase()})`)
      onClose()
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(e instanceof Error ? e.message : 'Could not change it')
    },
  })
  const mayChange = canSetDashboardPc(d, can)
  const st = p ? dashboardPcStatus(p) : null
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Dashboard PC: ${d.hostname}`}
      footer={
        <>
          <Button onClick={onClose}>{mayChange ? 'Cancel' : 'Close'}</Button>
          {mayChange ? (
            <Button
              variant={on ? 'danger' : 'primary'}
              icon={<MonitorCheck />}
              loading={set.isPending}
              onClick={() => set.mutate(!on)}
            >
              {on ? 'Turn off' : 'Turn on'}
            </Button>
          ) : null}
        </>
      }
    >
      <div className="flex flex-col gap-3 text-base">
        <p className="text-muted">{DASHBOARD_PC_TEXT}</p>
        {st && p ? (
          <div className="flex flex-col gap-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm text-muted">Now:</span>
              <StatusBadge status={st} />
              {p.for_username ? <span className="text-sm text-muted">for {p.for_username}</span> : null}
            </div>
            {p.detail ? <p className="text-sm break-words">{p.detail}</p> : null}
          </div>
        ) : null}
        {on && mayChange ? (
          <p className="text-sm text-muted">Turn off takes the Orbit certificate off this PC. The Orbit names stay: PC Helper needs them.</p>
        ) : null}
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}
