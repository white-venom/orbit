// Admin → Dashboard PCs (super admins, request 152): Windows PCs whose users open the Orbit dashboard. Orbit adds the
// Orbit names and trusts the Orbit certificate on each through remote control, and tries again while a PC is off.
// "Add PCs" and "Turn off" ask "Confirm it's you" once per save (lib/api.ts). The device page and the staff dialog's
// "Their PC(s)" use the same setting.
import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { MonitorCheck, PowerOff, Search } from 'lucide-react'
import { dashboardPcApi, DASHBOARD_PC_TEXT, dashboardPcStatus, type DashboardPcRow } from '@/lib/dashboard-pcs'
import { absoluteTime, relativeTime } from '@/lib/format'
import { isStepUpCancelled } from '@/lib/step-up'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Input } from '@/components/ui/form'
import { EmptyState, ErrorState, PageHeader } from '@/components/ui/feedback'
import { DataTable, type Column } from '@/components/ui/data-table'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'
import { PcPicker } from '@/components/pc-picker'

export function DashboardPcsPage() {
  const q = useQuery({
    queryKey: ['dashboard-pcs'],
    queryFn: dashboardPcApi.list,
    refetchInterval: (s) => (s.state.data?.some((r) => r.state === 'waiting') ? 30_000 : false),
  })
  const qc = useQueryClient()
  const toast = useToast()
  const [adding, setAdding] = useState(false)
  const [off, setOff] = useState<DashboardPcRow | null>(null)
  const turnOff = useMutation({
    mutationFn: (r: DashboardPcRow) => dashboardPcApi.bulk([r.device_id], false),
    onSuccess: (_x, r) => {
      toast.success(`${r.hostname}: turning off`)
      setOff(null)
      void qc.invalidateQueries({ queryKey: ['dashboard-pcs'] })
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not turn it off')
    },
  })

  const cols: Column<DashboardPcRow>[] = [
    { key: 'pc', header: 'PC', sort: (r) => r.hostname, cell: (r) => r.hostname },
    { key: 'ip', header: 'IP', mono: true, hideBelow: 'md', cell: (r) => r.primary_ip ?? '—' },
    { key: 'for', header: 'For', sort: (r) => r.for_username ?? '', cell: (r) => r.for_username ?? '—' },
    {
      key: 'state',
      header: 'State',
      sort: (r) => r.state,
      cell: (r) => (
        <div className="flex flex-col gap-1">
          <StatusBadge status={dashboardPcStatus(r)} />
          {r.state !== 'ready' && r.detail ? <span className="text-xs text-muted break-words">{r.detail}</span> : null}
        </div>
      ),
    },
    {
      key: 'set',
      header: 'Set by',
      hideBelow: 'lg',
      cell: (r) => (
        <span title={r.set_at ? absoluteTime(r.set_at) : undefined}>
          {r.set_by ?? '—'}
          {r.set_at ? `, ${relativeTime(r.set_at)}` : ''}
        </span>
      ),
    },
    {
      key: 'act',
      header: '',
      align: 'right',
      cell: (r) =>
        r.on ? (
          <Button size="sm" icon={<PowerOff />} onClick={() => setOff(r)}>
            Turn off
          </Button>
        ) : null,
    },
  ]

  return (
    <div className="mx-auto max-w-[1200px]">
      <PageHeader
        title="Dashboard PCs"
        description="PCs whose users open the Orbit dashboard. Orbit adds the Orbit names and trusts the Orbit certificate on each, and tries again while a PC is off."
        actions={
          <Button variant="primary" icon={<MonitorCheck />} onClick={() => setAdding(true)}>
            Add PCs
          </Button>
        }
      />
      <Card>
        {q.isError && !q.data ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : (
          <DataTable
            caption="Dashboard PCs"
            rows={q.data}
            loading={q.isLoading}
            columns={cols}
            rowKey={(r) => r.device_id}
            empty={
              <EmptyState title="No Dashboard PCs yet">
                Add the PCs of people who open the dashboard, or pick them in a staff member's "Their PC(s)".
              </EmptyState>
            }
          />
        )}
      </Card>
      {adding ? <AddPcsDialog onClose={() => setAdding(false)} /> : null}
      <ConfirmDialog
        open={off !== null}
        onOpenChange={(v) => !v && setOff(null)}
        title={`Turn off Dashboard PC on ${off?.hostname ?? ''}?`}
        body="Orbit takes the Orbit certificate off this PC (when it is on). The Orbit names stay: PC Helper needs them."
        confirmLabel="Turn off"
        loading={turnOff.isPending}
        onConfirm={() => off && turnOff.mutate(off)}
      />
    </div>
  )
}

function AddPcsDialog({ onClose }: { onClose: () => void }) {
  const [search, setSearch] = useState('')
  const [picked, setPicked] = useState<Set<number>>(new Set())
  const [error, setError] = useState<string | null>(null)
  const qc = useQueryClient()
  const toast = useToast()
  const cands = useQuery({ queryKey: ['dashboard-pc-candidates'], queryFn: () => dashboardPcApi.candidates() })
  const shown = useMemo(() => {
    const n = search.trim().toLowerCase()
    return (cands.data ?? []).filter((c) => !c.on && (!n || c.hostname.toLowerCase().includes(n) || (c.primary_ip ?? '').includes(n)))
  }, [cands.data, search])
  const save = useMutation({
    mutationFn: () => dashboardPcApi.bulk([...picked], true),
    onSuccess: (r) => {
      toast.success(`${r.changed} PC${r.changed === 1 ? '' : 's'} added${r.skipped.length ? `; skipped: ${r.skipped.join(', ')}` : ''}`)
      void qc.invalidateQueries({ queryKey: ['dashboard-pcs'] })
      void qc.invalidateQueries({ queryKey: ['dashboard-pc-candidates'] })
      onClose()
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setError(e instanceof Error ? e.message : 'Could not add the PCs')
    },
  })
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title="Add Dashboard PCs"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={picked.size === 0} loading={save.isPending} onClick={() => save.mutate()}>
            {picked.size ? `Add ${picked.size} PC${picked.size === 1 ? '' : 's'}` : 'Add'}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-3">
        <p className="text-base text-muted">{DASHBOARD_PC_TEXT}</p>
        <div className="relative">
          <Search aria-hidden className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted" />
          <Input
            className="pl-8"
            placeholder="Search PC name or IP"
            aria-label="Search PCs"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <PcPicker rows={shown} picked={picked} onChange={setPicked} loading={cands.isLoading} />
        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}
