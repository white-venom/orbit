// "RDP server serves a branch": the device-page card, the edit dialog, the re-apply rule dialog and the
// Locations "Servers for this branch" section. Rules live in backend/app/rdp_clients.py (decide_placement).
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, Pencil, Plus, ServerCog, Unlink, Wand2 } from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { useDevices, useTree } from '@/lib/queries'
import { onlineStatus } from '@/lib/status'
import { plural } from '@/lib/locations'
import { canServeBranch, pickableBranches, RULE_LABEL, serversOfBranch } from '@/lib/serves'
import type { Branch, DeviceDetail, DeviceSummary, ServesRuleMove, ServesRuleResult } from '@/lib/types'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ConfirmDialog, Dialog } from '@/components/ui/dialog'
import { Field, NativeSelect } from '@/components/ui/form'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, KeyValue, Skeleton } from '@/components/ui/feedback'
import { StatusBadge, StatusText } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { Mono } from '@/components/domain'

const errText = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback)

function useInvalidateServes() {
  const qc = useQueryClient()
  return () => {
    for (const key of ['device', 'devices', 'rdp-servers', 'rdp-sessions', 'pending', 'tree', 'overview'])
      void qc.invalidateQueries({ queryKey: [key] })
  }
}

// ---- Edit dialog -------------------------------------------------------------------------------------

export function ServesBranchDialog({
  device,
  branches,
  onClose,
}: {
  device: Pick<DeviceSummary, 'id' | 'hostname' | 'serves_branch_id' | 'serves_room_id'>
  branches: Branch[]
  onClose: () => void
}) {
  const toast = useToast()
  const invalidate = useInvalidateServes()
  const [branchId, setBranchId] = useState(device.serves_branch_id ? String(device.serves_branch_id) : '')
  const [roomId, setRoomId] = useState(device.serves_room_id ? String(device.serves_room_id) : '')
  const branch = branches.find((b) => b.id === Number(branchId)) ?? null
  const save = useMutation({
    mutationFn: () =>
      api.setServesBranch(device.id, {
        serves_branch_id: branchId ? Number(branchId) : null,
        serves_room_id: branchId && roomId ? Number(roomId) : null,
      }),
    onSuccess: (d) => {
      toast.success(d.serves_branch_name ? `${d.hostname} now serves ${d.serves_branch_name}` : `${d.hostname} no longer serves a branch`)
      invalidate()
      onClose()
    },
    onError: (e) => toast.error(errText(e, 'Could not save')),
  })
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Branch served by ${device.hostname}`}
      description="Staff of this branch can see the server and its sessions (read-only). Its new RDP clients are placed in this branch."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={save.isPending} onClick={() => save.mutate()}>
            Save
          </Button>
        </>
      }
    >
      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault()
          save.mutate()
        }}
      >
        <Field label="Serves branch">
          {(p) => (
            <NativeSelect
              {...p}
              value={branchId}
              onChange={(e) => {
                setBranchId(e.target.value)
                setRoomId('')
              }}
            >
              <option value="">Does not serve a branch</option>
              {branches.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name} ({b.code})
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Field
          label="Default room for new clients"
          help={
            branch
              ? 'Optional. Without it, new clients go to a room named "General" in this branch, or wait under Pending.'
              : 'Choose a branch first.'
          }
        >
          {(p) => (
            <NativeSelect {...p} value={roomId} disabled={!branch} onChange={(e) => setRoomId(e.target.value)}>
              <option value="">No default room</option>
              {(branch?.rooms ?? []).map((r) => (
                <option key={r.id} value={r.id}>
                  {r.name} ({r.code})
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <button type="submit" hidden />
      </form>
    </Dialog>
  )
}

// ---- Re-apply rule dialog ------------------------------------------------------------------------------

export function ServesRuleDialog({ server, onClose }: { server: Pick<DeviceSummary, 'id' | 'hostname' | 'serves_branch_name'>; onClose: () => void }) {
  const toast = useToast()
  const invalidate = useInvalidateServes()
  const preview = useQuery({
    queryKey: ['serves-rule-preview', server.id],
    queryFn: () => api.applyServesRule(server.id, true),
    gcTime: 0,
    staleTime: 0,
    refetchOnWindowFocus: false,
  })
  const apply = useMutation({
    mutationFn: () => api.applyServesRule(server.id, false),
    onSuccess: (r: ServesRuleResult) => {
      toast.success(`${plural(r.moves.length, 'device')} placed`)
      invalidate()
      onClose()
    },
    onError: (e) => toast.error(errText(e, 'Could not place the devices')),
  })
  const data = preview.data
  const moveCols: Column<ServesRuleMove>[] = [
    {
      key: 'host',
      header: 'Device',
      sort: (m) => m.hostname,
      cell: (m) => (
        <span className="flex flex-wrap items-center gap-2">
          <Mono className="font-medium text-text">{m.hostname}</Mono>
          {m.multi_branch ? <StatusBadge status={{ kind: 'warn', label: 'Several branches' }} /> : null}
        </span>
      ),
    },
    {
      key: 'to',
      header: 'Goes to',
      sort: (m) => m.to_label,
      cell: (m) => (
        <span className="inline-flex items-center gap-1.5">
          <ArrowRight className="size-3.5 text-subtle" aria-hidden />
          {m.to_label}
        </span>
      ),
    },
    { key: 'rule', header: 'Rule', cell: (m) => <span className="text-muted">{RULE_LABEL[m.rule]}</span>, hideBelow: 'sm' },
  ]
  type Stay = ServesRuleResult['stay_pending'][number]
  const stayCols: Column<Stay>[] = [
    { key: 'host', header: 'Device', sort: (s) => s.hostname, cell: (s) => <Mono>{s.hostname}</Mono> },
    { key: 'why', header: 'Why it stays pending', cell: (s) => <span className="text-muted">{s.reason}</span> },
  ]
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      size="detail"
      title={`Re-apply server rule for ${server.hostname}`}
      description={`Places this server's RDP clients that have no room yet (last 30 days). Devices already in a room never move. Nothing changes until you confirm.`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={!data || data.moves.length === 0} loading={apply.isPending} onClick={() => apply.mutate()}>
            {data ? `Place ${plural(data.moves.length, 'device')}` : 'Place devices'}
          </Button>
        </>
      }
    >
      {preview.isLoading ? (
        <div className="flex flex-col gap-2">
          <Skeleton />
          <Skeleton />
        </div>
      ) : preview.isError ? (
        <p role="alert" className="rounded-md bg-crit-soft px-3 py-2 text-sm text-crit">
          {errText(preview.error, 'Could not load the preview')}
        </p>
      ) : data ? (
        <div className="flex flex-col gap-4">
          <div className="flex flex-wrap gap-2" aria-label="Summary">
            <StatusBadge status={{ kind: 'info', label: `${plural(data.moves.length, 'device')} will be placed` }} />
            <StatusBadge status={{ kind: data.stay_pending.length ? 'warn' : 'unknown', label: `${data.stay_pending.length} stay pending` }} />
          </div>
          <section className="flex flex-col gap-2">
            <h3 className="text-sm font-medium">Will be placed</h3>
            <div className="rounded-md border border-border">
              <DataTable
                caption="Devices that will be placed"
                rows={data.moves}
                columns={moveCols}
                rowKey={(m) => m.id}
                pageSize={10}
                empty={<EmptyState title="Nothing to place">Every client of this server already has a room.</EmptyState>}
              />
            </div>
          </section>
          {data.stay_pending.length > 0 ? (
            <section className="flex flex-col gap-2">
              <h3 className="text-sm font-medium">Stay pending</h3>
              <div className="rounded-md border border-border">
                <DataTable caption="Devices that stay pending" rows={data.stay_pending} columns={stayCols} rowKey={(s) => s.id} pageSize={10} />
              </div>
            </section>
          ) : null}
        </div>
      ) : null}
    </Dialog>
  )
}

// ---- Device page card -------------------------------------------------------------------------------

export function ServesBranchCard({ d }: { d: DeviceDetail }) {
  const { can, user } = useAuth()
  const tree = useTree()
  const [open, setOpen] = useState<'edit' | 'rule' | null>(null)
  const scope = user?.scope
  const branches = pickableBranches(tree.data ?? [], scope)
  const ownsCurrent = d.serves_branch_id == null || !!scope?.all || !!scope?.branch_ids.includes(d.serves_branch_id)
  const canEdit = can('devices.manage') && !d.view_only && ownsCurrent && branches.length > 0
  if (!canServeBranch(d)) return null
  return (
    <Card>
      <CardHeader
        title="Serves branch"
        actions={
          canEdit ? (
            <Button size="sm" icon={<Pencil />} onClick={() => setOpen('edit')} aria-label={`Edit the branch served by ${d.hostname}`}>
              Edit
            </Button>
          ) : null
        }
      />
      <CardBody className="flex flex-col gap-3">
        {d.serves_branch_name ? (
          <KeyValue
            items={[
              ['Branch', d.serves_branch_name],
              ['Default room', d.serves_room_name ?? <span className="text-muted">None (a room named “General”, else Pending)</span>],
            ]}
          />
        ) : (
          <p className="text-sm text-muted">Not set. New RDP clients of this server are placed by the naming rule only.</p>
        )}
        {d.view_only ? (
          <p className="text-xs text-subtle">
            You can see this server because it serves {d.serves_branch_name ?? 'your branch'}. It is read-only for you.
          </p>
        ) : null}
        {canEdit && d.serves_branch_id ? (
          <div>
            <Button size="sm" icon={<Wand2 />} onClick={() => setOpen('rule')}>
              Re-apply server rule…
            </Button>
          </div>
        ) : null}
      </CardBody>
      {open === 'edit' ? <ServesBranchDialog device={d} branches={branches} onClose={() => setOpen(null)} /> : null}
      {open === 'rule' ? <ServesRuleDialog server={d} onClose={() => setOpen(null)} /> : null}
    </Card>
  )
}

// ---- Locations: servers for a branch ------------------------------------------------------------------

export function BranchServersSection({ branch }: { branch: Branch }) {
  const { can, user } = useAuth()
  const toast = useToast()
  const invalidate = useInvalidateServes()
  const editable = !!user?.scope.all && can('devices.manage')
  const rdp = useDevices({ type: 'rdp_server', limit: 500 })
  const plain = useDevices({ type: 'server', limit: 500 })
  const all = useMemo(() => [...(rdp.data?.items ?? []), ...(plain.data?.items ?? [])], [rdp.data, plain.data])
  const serving = serversOfBranch(all, branch.id)
  const others = all.filter((s) => s.serves_branch_id !== branch.id).sort((a, b) => a.hostname.localeCompare(b.hostname))
  const [pick, setPick] = useState('')
  const [removing, setRemoving] = useState<DeviceSummary | null>(null)
  const loading = rdp.isLoading || plain.isLoading

  const set = useMutation({
    mutationFn: ({ id, serves }: { id: number; serves: number | null }) => api.setServesBranch(id, { serves_branch_id: serves }),
    onSuccess: (d) => {
      toast.success(d.serves_branch_id ? `${d.hostname} now serves ${branch.name}` : `${d.hostname} no longer serves ${branch.name}`)
      setPick('')
      setRemoving(null)
      invalidate()
    },
    onError: (e) => toast.error(errText(e, 'Could not save')),
  })

  return (
    <Card>
      <div className="flex min-h-11 flex-wrap items-center justify-between gap-x-3 gap-y-2 border-b border-border px-4 py-2">
        <div className="min-w-0">
          <h2 className="flex items-center gap-2 text-md font-medium">
            <ServerCog className="size-4 text-subtle" aria-hidden />
            Servers for this branch
          </h2>
          <p className="text-xs text-subtle">
            Staff of {branch.name} see these servers and their sessions, and new RDP clients are placed here.
          </p>
        </div>
        {editable ? (
          <div className="flex flex-wrap items-center gap-2">
            <NativeSelect aria-label={`Server to add to ${branch.name}`} className="h-7 w-56 text-sm" value={pick} onChange={(e) => setPick(e.target.value)}>
              <option value="">Choose a server…</option>
              {others.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.hostname}
                  {s.serves_branch_name ? ` (serves ${s.serves_branch_name})` : ''}
                </option>
              ))}
            </NativeSelect>
            <Button
              size="sm"
              icon={<Plus />}
              disabled={!pick}
              loading={set.isPending && !removing}
              onClick={() => set.mutate({ id: Number(pick), serves: branch.id })}
            >
              Add server
            </Button>
          </div>
        ) : null}
      </div>
      {loading ? (
        <div className="flex flex-col gap-2 p-4">
          <Skeleton />
          <Skeleton />
        </div>
      ) : serving.length === 0 ? (
        <EmptyState title="No server serves this branch">
          {editable ? 'Add the RDP servers that the PCs of this branch use.' : 'An admin with access to all branches can add them.'}
        </EmptyState>
      ) : (
        <ul className="divide-y divide-border" aria-label={`Servers for ${branch.name}`}>
          {serving.map((s) => (
            <li key={s.id} className="flex min-h-10 flex-wrap items-center gap-x-3 gap-y-1 px-4 py-1.5 text-sm">
              <Link to={`/devices/${s.id}`} className="font-mono font-medium text-link hover:underline">
                {s.hostname}
              </Link>
              <StatusText status={onlineStatus[s.online]} />
              <span className="text-muted">{s.serves_room_name ? `Default room: ${s.serves_room_name}` : 'No default room'}</span>
              {s.sessions_count != null ? <span className="text-muted tabular-nums">{plural(s.sessions_count, 'session')}</span> : null}
              {editable ? (
                <span className="ml-auto">
                  <Tooltip content={`Stop serving ${branch.name}`}>
                    <Button size="icon-sm" variant="ghost" aria-label={`Stop ${s.hostname} serving ${branch.name}`} onClick={() => setRemoving(s)}>
                      <Unlink />
                    </Button>
                  </Tooltip>
                </span>
              ) : null}
            </li>
          ))}
        </ul>
      )}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(v) => !v && setRemoving(null)}
        title={`Stop ${removing?.hostname ?? 'server'} serving ${branch.name}?`}
        body={`Staff of ${branch.name} will no longer see this server. Devices already placed stay where they are.`}
        confirmLabel="Stop serving"
        loading={set.isPending && removing !== null}
        onConfirm={() => removing && set.mutate({ id: removing.id, serves: null })}
      />
    </Card>
  )
}
